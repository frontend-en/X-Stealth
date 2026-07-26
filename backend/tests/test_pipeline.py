from __future__ import annotations

import unittest
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from src.agent.pipeline import OpenAIStageClient, PipelineOrchestrator, StageResult
from src.api.schemas import PipelineStage, PipelineUsage, PostCandidate, TrendReport, UpdatePipelineAgentRequest
from src.config import Settings
from src.services.queue_service import QueueService
from tests.fakes import InMemoryStore


class FakeStageClient:
    async def run(self, stage_id: str, prompt: str, *, use_web_search: bool) -> StageResult:
        candidates = [PostCandidate(id="candidate-1", text="A useful post about a clear B2B offer.", score=82)] if stage_id == "ghostwriter" else []
        recommendation = "Candidate ready for review." if stage_id == "chief" else ""
        return StageResult(summary=f"{stage_id} completed", candidates=candidates, finalRecommendation=recommendation)


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    def _orchestrator(self, client: FakeStageClient | None = None, store: InMemoryStore | None = None):
        state = store or InMemoryStore()
        return PipelineOrchestrator(Settings(), QueueService(state), store=state, client=client or FakeStageClient()), state

    async def test_normalize_result_truncates_overlong_candidate(self) -> None:
        result = StageResult.model_validate(
            OpenAIStageClient._normalize_result({"summary": "ok", "candidates": [{"id": "candidate-1", "text": "x" * 281, "score": 8}]})
        )
        self.assertEqual(len(result.candidates[0].text), 280)
        self.assertEqual(result.candidates[0].score, 80)

    async def test_response_usage_includes_tokens_search_and_current_model_price(self) -> None:
        response = SimpleNamespace(
            model="gpt-5.6-luna",
            usage=SimpleNamespace(
                input_tokens=1_000,
                input_tokens_details=SimpleNamespace(cached_tokens=200),
                output_tokens=100,
                output_tokens_details=SimpleNamespace(reasoning_tokens=30),
            ),
            output=[SimpleNamespace(type="web_search_call"), SimpleNamespace(type="message")],
        )

        usage = OpenAIStageClient._usage_from_response(response, "gpt-5.6-luna")

        self.assertTrue(usage.pricingAvailable)
        self.assertEqual(usage.inputTokens, 1_000)
        self.assertEqual(usage.cachedInputTokens, 200)
        self.assertEqual(usage.outputTokens, 100)
        self.assertEqual(usage.reasoningTokens, 30)
        self.assertEqual(usage.webSearchCalls, 1)
        self.assertAlmostEqual(usage.inputCostUsd, 0.00082)
        self.assertAlmostEqual(usage.outputCostUsd, 0.0006)
        self.assertAlmostEqual(usage.webSearchCostUsd, 0.01)
        self.assertAlmostEqual(usage.totalCostUsd, 0.01142)

    async def test_pipeline_aggregates_live_stage_usage(self) -> None:
        class MeteredClient(FakeStageClient):
            async def run(self, stage_id: str, prompt: str, *, use_web_search: bool) -> StageResult:
                result = await super().run(stage_id, prompt, use_web_search=use_web_search)
                result.usage = PipelineUsage(
                    model="gpt-5.6-luna",
                    inputTokens=100,
                    outputTokens=25,
                    webSearchCalls=1 if use_web_search else 0,
                    pricingAvailable=True,
                    inputCostUsd=0.0001,
                    outputCostUsd=0.00015,
                    webSearchCostUsd=0.01 if use_web_search else 0,
                    totalCostUsd=0.01025 if use_web_search else 0.00025,
                )
                return result

        orchestrator, _ = self._orchestrator(MeteredClient())
        conversation = orchestrator.create_conversation("Test")
        _, run = orchestrator.start(conversation.id, "Draft a post")
        await orchestrator.tasks[run.id]

        finished = orchestrator.get_run(run.id)
        self.assertEqual(finished.usage.inputTokens, 700)
        self.assertEqual(finished.usage.outputTokens, 175)
        self.assertEqual(finished.usage.webSearchCalls, 1)
        self.assertTrue(finished.usage.pricingAvailable)
        self.assertAlmostEqual(finished.usage.totalCostUsd, 0.01175)

    async def test_pipeline_persists_a_human_gated_draft(self) -> None:
        orchestrator, _ = self._orchestrator()
        conversation = orchestrator.create_conversation("Test")
        _, run = orchestrator.start(conversation.id, "Draft a B2B post")
        await orchestrator.tasks[run.id]

        finished = orchestrator.get_run(run.id)
        self.assertIsNotNone(finished)
        self.assertEqual(finished.status, "completed")
        self.assertEqual(finished.progress, 100)

        draft = orchestrator.create_draft(run.id, "candidate-1")
        self.assertEqual(draft.status, "draft")
        self.assertEqual(orchestrator.queue_service.get_item(draft.id).text, finished.candidates[0].text)

    async def test_completion_event_is_published_after_chief_message_is_saved(self) -> None:
        orchestrator, _ = self._orchestrator()
        conversation = orchestrator.create_conversation("Test")
        _, run = orchestrator.start(conversation.id, "Draft a post")
        messages_at_completion: list[str] = []
        publish = orchestrator._publish

        def observe_completion(run_id: str, event_type: str, data: dict) -> None:
            if event_type == "run_completed":
                detail = orchestrator.get_conversation(conversation.id)
                messages_at_completion.extend(message.content for message in detail.messages if message.role == "assistant")
            publish(run_id, event_type, data)

        orchestrator._publish = observe_completion  # type: ignore[method-assign]
        await orchestrator.tasks[run.id]

        self.assertEqual(messages_at_completion, ["Candidate ready for review."])

    async def test_agent_configurations_are_editable_and_snapshotted_per_run(self) -> None:
        orchestrator, _ = self._orchestrator()
        configs = orchestrator.list_agent_configs()
        self.assertEqual([item.id for item in configs], [
            "trend_research", "strategy", "ghostwriter", "hook_editor", "brand_editor", "fact_policy", "chief",
        ])

        original = next(item for item in configs if item.id == "ghostwriter")
        updated = orchestrator.update_agent_config(
            "ghostwriter",
            UpdatePipelineAgentRequest(
                name="Draft Specialist",
                russianName="Автор вариантов",
                role="Создаёт варианты для проверки",
                description="Готовит варианты для редакционного просмотра.",
                instructions="Подготовь варианты с ясным практическим выводом.",
            ),
        )
        self.assertEqual(updated.sequence, original.sequence)
        self.assertFalse(updated.usesWebSearch)

        conversation = orchestrator.create_conversation("Test")
        _, first_run = orchestrator.start(conversation.id, "Draft a post")
        first_stage = next(item for item in first_run.stages if item.id == "ghostwriter")
        self.assertEqual(first_stage.name, "Draft Specialist")
        self.assertEqual(first_stage.instructions, "Подготовь варианты с ясным практическим выводом.")
        prompt = json.loads(orchestrator._prompt(first_run, "Draft a post", first_stage))
        self.assertEqual(prompt["stageInstructions"], first_stage.instructions)

        orchestrator.update_agent_config(
            "ghostwriter",
            UpdatePipelineAgentRequest(
                name="New Draft Specialist",
                russianName=updated.russianName,
                role=updated.role,
                description=updated.description,
                instructions=updated.instructions,
            ),
        )
        self.assertEqual(next(item for item in orchestrator.get_run(first_run.id).stages if item.id == "ghostwriter").name, "Draft Specialist")

        _, second_run = orchestrator.start(conversation.id, "Draft another post")
        self.assertEqual(next(item for item in second_run.stages if item.id == "ghostwriter").name, "New Draft Specialist")
        await orchestrator.tasks[first_run.id]
        await orchestrator.tasks[second_run.id]

    async def test_viral_writing_framework_is_injected_for_editorial_stages(self) -> None:
        orchestrator, _ = self._orchestrator()
        conversation = orchestrator.create_conversation("Test")
        _, run = orchestrator.start(conversation.id, "Draft a post")

        ghostwriter = next(item for item in run.stages if item.id == "ghostwriter")
        ghostwriter_prompt = json.loads(orchestrator._prompt(run, "Draft a post", ghostwriter))
        guidance = ghostwriter_prompt["viralWritingGuidance"]
        self.assertIsNotNone(guidance)
        self.assertIn("Philosophical Post framework", guidance["framework"])
        self.assertIn("exactly three concise candidates", guidance["stageFocus"])
        self.assertIn("280 characters", guidance["framework"])

        researcher = next(item for item in run.stages if item.id == "trend_research")
        researcher_prompt = json.loads(orchestrator._prompt(run, "Draft a post", researcher))
        self.assertIsNone(researcher_prompt["viralWritingGuidance"])

        await orchestrator.tasks[run.id]

    async def test_unknown_agent_configuration_cannot_be_updated(self) -> None:
        orchestrator, _ = self._orchestrator()
        request = UpdatePipelineAgentRequest(
            name="Missing",
            russianName="Отсутствует",
            role="Нет",
            description="Нет конфигурации.",
            instructions="Не используется.",
        )
        with self.assertRaisesRegex(ValueError, "not found"):
            orchestrator.update_agent_config("missing", request)

    async def test_retry_is_limited_to_the_failed_stage(self) -> None:
        class FailingClient(FakeStageClient):
            def __init__(self) -> None:
                self.failed = False

            async def run(self, stage_id: str, prompt: str, *, use_web_search: bool) -> StageResult:
                if stage_id == "strategy" and not self.failed:
                    self.failed = True
                    raise RuntimeError("temporary error")
                return await super().run(stage_id, prompt, use_web_search=use_web_search)

        orchestrator, _ = self._orchestrator(FailingClient())
        conversation = orchestrator.create_conversation("Test")
        _, run = orchestrator.start(conversation.id, "Draft a post")
        await orchestrator.tasks[run.id]
        self.assertEqual(orchestrator.get_run(run.id).status, "failed")

        orchestrator.retry(run.id)
        await orchestrator.tasks[run.id]
        self.assertEqual(orchestrator.get_run(run.id).status, "completed")

    async def test_sessions_remain_durable_after_restart(self) -> None:
        store = InMemoryStore()
        orchestrator, _ = self._orchestrator(store=store)
        first = orchestrator.create_conversation("First")
        second = orchestrator.create_conversation("Second")
        self.assertEqual((first.sessionNumber, second.sessionNumber), (1, 2))

        self.assertTrue(orchestrator.delete_conversation(first.id))
        restarted, _ = self._orchestrator(store=store)
        self.assertIsNone(restarted.get_conversation_by_number(first.sessionNumber))
        third = restarted.create_conversation("Third")
        self.assertEqual(third.sessionNumber, 3)

    async def test_pipeline_prompt_contains_fresh_trend_radar_context(self) -> None:
        orchestrator, _ = self._orchestrator()
        now = datetime.now(timezone.utc)
        report = TrendReport(
            id="trend-today",
            reportDate=now.astimezone(ZoneInfo(orchestrator.settings.trend_radar_timezone)).date().isoformat(),
            status="completed",
            topic="AI-автоматизация",
            summary="Свежий проверенный контекст.",
            pipelineContext=json.dumps({"topic": "AI-автоматизация", "sources": []}),
            createdAt=now,
            updatedAt=now,
        )
        orchestrator.trend_reports.save(report)
        conversation = orchestrator.create_conversation("Test")
        _, run = orchestrator.start(conversation.id, "Draft a post")
        await orchestrator.tasks[run.id]

        prompt = json.loads(orchestrator._prompt(run, "Draft a post", PipelineStage(id="chief", name="Chief", role="Chief")))
        self.assertTrue(prompt["trendRadar"]["available"])
        self.assertEqual(prompt["trendRadar"]["topic"], "AI-автоматизация")


if __name__ == "__main__":
    unittest.main()
