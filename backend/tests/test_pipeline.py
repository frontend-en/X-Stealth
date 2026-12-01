from __future__ import annotations

import asyncio
import unittest
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from src.agent.pipeline import OpenAIStageClient, PipelineOrchestrator, StageResult
from pydantic import ValidationError

from src.api.schemas import (
    CreateChatMessageRequest,
    CreateConversationRequest,
    CreatePipelineDraftRequest,
    PipelineStage,
    PipelineUsage,
    PostCandidate,
    ProductBrief,
    TrendReport,
    UpdatePipelineAgentRequest,
)
from src.config import Settings
from src.services.queue_service import QueueService
from tests.fakes import InMemoryStore


class FakeStageClient:
    async def run(self, stage_id: str, prompt: str, *, use_web_search: bool) -> StageResult:
        candidates = [PostCandidate(id="candidate-1", text="A useful post about a clear B2B offer.", score=82)] if stage_id == "ghostwriter" else []
        recommendation = "Candidate ready for review." if stage_id == "chief" else ""
        return StageResult(summary=f"{stage_id} completed", candidates=candidates, finalRecommendation=recommendation)


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    def _orchestrator(
        self,
        client: FakeStageClient | None = None,
        store: InMemoryStore | None = None,
        *,
        user_id: str = "user-a",
    ):
        state = store or InMemoryStore()
        return PipelineOrchestrator(Settings(), state, user_id=user_id, client=client or FakeStageClient()), state

    async def test_pipeline_orchestrator_rejects_a_blank_owner(self) -> None:
        with self.assertRaisesRegex(ValueError, "non-empty user_id"):
            PipelineOrchestrator(Settings(), InMemoryStore(), user_id="   ", client=FakeStageClient())

    async def test_persisted_pipeline_records_carry_the_server_owner(self) -> None:
        orchestrator, store = self._orchestrator(user_id="user-a")

        conversation = orchestrator.create_conversation("Owned session")
        message, run = orchestrator.start(conversation.id, "Draft a safe post")

        self.assertEqual(conversation.userId, "user-a")
        self.assertEqual(message.userId, "user-a")
        self.assertEqual(run.userId, "user-a")
        self.assertEqual(store.tables["conversations"][conversation.id]["userId"], "user-a")
        self.assertEqual(store.tables["chat_messages"][message.id]["userId"], "user-a")
        self.assertEqual(store.tables["pipeline_runs"][run.id]["userId"], "user-a")
        await orchestrator.tasks[run.id]

    async def test_pipeline_run_ids_remain_unique_when_the_clock_is_frozen(self) -> None:
        """Catches timestamp-only pipeline IDs that overwrite a completed run."""
        orchestrator, store = self._orchestrator()
        conversation = orchestrator.create_conversation("Frozen clock")
        fixed = datetime(2026, 9, 1, 10, tzinfo=timezone.utc)

        with patch("src.agent.pipeline._now", return_value=fixed):
            _, first = orchestrator.start(conversation.id, "First draft")
            await orchestrator.tasks[first.id]
            _, second = orchestrator.start(conversation.id, "Second draft")
            await orchestrator.tasks[second.id]

        self.assertNotEqual(first.id, second.id)
        self.assertEqual(len(store.tables["pipeline_runs"]), 2)

    async def test_pipeline_create_requests_reject_client_supplied_owner(self) -> None:
        with self.assertRaises(ValidationError):
            CreateConversationRequest.model_validate({"title": "Owned", "userId": "attacker"})
        with self.assertRaises(ValidationError):
            CreateChatMessageRequest.model_validate({"content": "Draft", "userId": "attacker"})
        with self.assertRaises(ValidationError):
            CreatePipelineDraftRequest.model_validate({"candidateId": "candidate-1", "userId": "attacker"})
        with self.assertRaises(ValidationError):
            UpdatePipelineAgentRequest.model_validate(
                {
                    "name": "Injected",
                    "russianName": "Внедрённый",
                    "role": "Недопустимый владелец",
                    "description": "Проверка границы публичной схемы.",
                    "instructions": "Не принимать userId от клиента.",
                    "userId": "attacker",
                }
            )

    async def test_normalize_result_uses_weighted_length_without_slicing_urls(self) -> None:
        link = "https://example.com/" + "x" * 300
        result = StageResult.model_validate(
            OpenAIStageClient._normalize_result({"summary": "ok", "candidates": [
                {"id": "overlong", "text": "中" * 141, "score": 8},
                {"id": "with-link", "text": link, "score": 8},
            ]})
        )
        self.assertEqual([candidate.text for candidate in result.candidates], [link])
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
        orchestrator, store = self._orchestrator()
        conversation = orchestrator.create_conversation("Test")
        _, run = orchestrator.start(conversation.id, "Draft a B2B post")
        await orchestrator.tasks[run.id]

        finished = orchestrator.get_run(run.id)
        self.assertIsNotNone(finished)
        self.assertEqual(finished.status, "completed")
        self.assertEqual(finished.progress, 100)

        draft = orchestrator.create_draft(
            run.id,
            "candidate-1",
            queue_service=QueueService(store, user_id="user-a"),
        )
        self.assertEqual(draft.status, "draft")
        self.assertEqual(draft.userId, "user-a")
        self.assertEqual(QueueService(store, user_id="user-a").get_item(draft.id).text, finished.candidates[0].text)

    async def test_concurrent_candidate_saves_return_one_row(self) -> None:
        orchestrator, store = self._orchestrator()
        conversation = orchestrator.create_conversation("Test")
        _, run = orchestrator.start(conversation.id, "Draft an original post")
        await orchestrator.tasks[run.id]

        def save():
            return orchestrator.create_draft(
                run.id, "candidate-1", queue_service=QueueService(store, user_id="user-a"),
            )

        results = await asyncio.gather(*(asyncio.to_thread(save) for _ in range(8)))
        self.assertEqual(len({item.id for item in results}), 1)
        self.assertEqual(store.queue_items(10, user_id="user-a")[1], 1)

    async def test_terminal_snapshot_closes_stream_immediately(self) -> None:
        orchestrator, _ = self._orchestrator()
        conversation = orchestrator.create_conversation("Test")
        _, run = orchestrator.start(conversation.id, "Draft a post")
        await orchestrator.tasks[run.id]
        stream = orchestrator.stream(run.id)
        self.assertIn("event: snapshot", await anext(stream))
        with self.assertRaises(StopAsyncIteration):
            await asyncio.wait_for(anext(stream), timeout=0.2)

    async def test_legacy_candidate_draft_is_reused_after_claim_and_edit(self) -> None:
        orchestrator, store = self._orchestrator()
        conversation = orchestrator.create_conversation("Test")
        _, run = orchestrator.start(conversation.id, "Draft a post")
        await orchestrator.tasks[run.id]
        candidate = orchestrator.get_run(run.id).candidates[0]
        queue = QueueService(store, "user-a")
        legacy = queue.create_item(candidate.text, source=f"ai_studio:{run.id}")
        original = orchestrator.create_draft(run.id, candidate.id, queue_service=queue)
        self.assertEqual(original.id, legacy.id)
        queue.update_item(legacy.id, text="Revised by the operator")
        self.assertEqual(orchestrator.create_draft(run.id, candidate.id, queue_service=queue).id, legacy.id)
        self.assertEqual(queue.list_items()[1], 1)

    async def test_interrupted_run_resumes_with_original_task_and_options(self) -> None:
        orchestrator, store = self._orchestrator()
        conversation = orchestrator.create_conversation("Test")
        product = orchestrator.products.create(ProductBrief(name="Example", description="Example product"))
        message, run = orchestrator.start(conversation.id, "Original task", custom_prompt="Keep it concise", product_id=product.id)
        task = orchestrator.tasks[run.id]
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        restarted, _ = self._orchestrator(store=store)
        self.assertEqual(restarted.get_run(run.id).status, "interrupted")
        restarted.retry(run.id)
        await restarted.tasks[run.id]
        finished = restarted.get_run(run.id)
        self.assertEqual(finished.status, "completed")
        self.assertEqual((finished.messageId, finished.product.id, finished.customPrompt),
                         (message.id, product.id, "Keep it concise"))

    async def test_pipeline_rejects_a_draft_service_for_a_different_owner(self) -> None:
        orchestrator, store = self._orchestrator(user_id="user-a")
        conversation = orchestrator.create_conversation("Test")
        _, run = orchestrator.start(conversation.id, "Draft a B2B post")
        await orchestrator.tasks[run.id]

        with self.assertRaisesRegex(ValueError, "owner"):
            orchestrator.create_draft(
                run.id,
                "candidate-1",
                queue_service=QueueService(store, user_id="user-b"),
            )

        self.assertEqual(QueueService(store, user_id="user-a").list_items(), ([], 0))
        self.assertEqual(QueueService(store, user_id="user-b").list_items(), ([], 0))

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

    async def test_default_agent_configs_are_templates_and_only_owner_overrides_are_persisted(self) -> None:
        store = InMemoryStore()
        owner_a, _ = self._orchestrator(store=store, user_id="user-a")
        owner_b, _ = self._orchestrator(store=store, user_id="user-b")

        self.assertEqual(store.tables["pipeline_agent_configs"], {})
        default_name = next(item.name for item in owner_b.list_agent_configs() if item.id == "ghostwriter")
        owner_a.update_agent_config(
            "ghostwriter",
            UpdatePipelineAgentRequest(
                name="User A Ghostwriter",
                russianName="Автор A",
                role="Готовит варианты для A",
                description="Приватная настройка владельца A.",
                instructions="Пиши только в стиле владельца A.",
            ),
        )
        owner_b.update_agent_config(
            "ghostwriter",
            UpdatePipelineAgentRequest(
                name="User B Ghostwriter",
                russianName="Автор B",
                role="Готовит варианты для B",
                description="Приватная настройка владельца B.",
                instructions="Пиши только в стиле владельца B.",
            ),
        )

        overrides = list(store.tables["pipeline_agent_configs"].values())
        self.assertEqual(len(overrides), 2)
        self.assertEqual({item["userId"] for item in overrides}, {"user-a", "user-b"})
        self.assertEqual(next(item.name for item in owner_a.list_agent_configs() if item.id == "ghostwriter"), "User A Ghostwriter")
        self.assertNotEqual(default_name, "User B Ghostwriter")
        self.assertEqual(next(item.name for item in owner_b.list_agent_configs() if item.id == "ghostwriter"), "User B Ghostwriter")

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
        self.assertIn("280 weighted characters", guidance["framework"])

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
                self.calls: list[tuple[str, str | None, str]] = []

            async def run(self, stage_id: str, prompt: str, *, use_web_search: bool) -> StageResult:
                payload = json.loads(prompt)
                self.calls.append((stage_id, payload["customPrompt"], payload["product"]["guidance"]))
                if stage_id == "strategy" and not self.failed:
                    self.failed = True
                    raise RuntimeError("temporary error")
                return await super().run(stage_id, prompt, use_web_search=use_web_search)

        client = FailingClient()
        orchestrator, store = self._orchestrator(client)
        conversation = orchestrator.create_conversation("Test")
        custom_prompt = "Write for artists looking for TikTok creators."
        brief = ProductBrief(name="Lumix", description="Find TikTok creators.", guidance="Focus on indie releases.")
        product = orchestrator.products.create(brief)
        _, run = orchestrator.start(conversation.id, "Draft a post", custom_prompt=custom_prompt, product_id=product.id)
        await orchestrator.tasks[run.id]
        self.assertEqual(orchestrator.get_run(run.id).status, "failed")
        orchestrator.products.update(product.id, brief.model_copy(update={"guidance": "Focus on labels."}))

        orchestrator, _ = self._orchestrator(client, store)
        orchestrator.retry(run.id)
        await orchestrator.tasks[run.id]
        self.assertEqual(orchestrator.get_run(run.id).status, "completed")
        expected_stages = [stage.id for stage in run.stages]
        expected_stages.insert(1, "strategy")
        self.assertEqual(client.calls, [(stage_id, custom_prompt, brief.guidance) for stage_id in expected_stages])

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

    async def test_pipeline_store_reads_writes_and_session_numbers_are_owner_scoped(self) -> None:
        store = InMemoryStore()
        owner_a, _ = self._orchestrator(store=store, user_id="user-a")
        owner_b, _ = self._orchestrator(store=store, user_id="user-b")

        conversation_a = owner_a.create_conversation("User A")
        _, run_a = owner_a.start(conversation_a.id, "Draft for A")
        conversation_b = owner_b.create_conversation("User B")

        listed_b, total_b = owner_b.list_conversations(limit=50, offset=0)
        self.assertEqual(conversation_a.sessionNumber, 1)
        self.assertEqual(conversation_b.sessionNumber, 1)
        self.assertEqual([item.id for item in listed_b], [conversation_b.id])
        self.assertEqual(total_b, 1)
        self.assertIsNone(owner_b.get_conversation(conversation_a.id))
        self.assertIsNone(owner_b.get_run(run_a.id))
        self.assertFalse(owner_b.delete_conversation(conversation_a.id))
        await owner_a.tasks[run_a.id]

    async def test_pipeline_prompt_contains_fresh_trend_radar_context(self) -> None:
        orchestrator, store = self._orchestrator()
        now = datetime.now(timezone.utc)
        report = TrendReport(
            id="trend-today",
            userId="user-a",
            reportDate=now.astimezone(ZoneInfo(orchestrator.settings.trend_radar_timezone)).date().isoformat(),
            status="completed",
            topic="AI-автоматизация",
            summary="Свежий проверенный контекст.",
            pipelineContext=json.dumps({"topic": "AI-автоматизация", "sources": []}),
            createdAt=now,
            updatedAt=now,
        )
        store.upsert(
            "trend_reports",
            {**report.model_dump(mode="json"), "userId": "user-a"},
            report_date=report.reportDate,
            created_at=report.createdAt,
            status=report.status,
            user_id="user-a",
        )
        conversation = orchestrator.create_conversation("Test")
        _, run = orchestrator.start(conversation.id, "Draft a post")
        await orchestrator.tasks[run.id]

        prompt = json.loads(orchestrator._prompt(run, "Draft a post", PipelineStage(id="chief", name="Chief", role="Chief")))
        self.assertTrue(prompt["trendRadar"]["available"])
        self.assertEqual(prompt["trendRadar"]["topic"], "AI-автоматизация")

    async def test_pipeline_prompt_uses_only_the_owner_trend_context(self) -> None:
        store = InMemoryStore()
        owner_b, _ = self._orchestrator(store=store, user_id="user-b")
        now = datetime.now(timezone.utc)
        report_date = now.astimezone(ZoneInfo(owner_b.settings.trend_radar_timezone)).date().isoformat()
        for user_id, topic, created_at in (
            ("user-b", "User B trend", now),
            ("user-a", "User A private trend", now + timedelta(microseconds=1)),
        ):
            report = TrendReport(
                id=f"trend-{user_id}",
                userId=user_id,
                reportDate=report_date,
                status="completed",
                topic=topic,
                pipelineContext=json.dumps({"topic": topic, "sources": []}),
                createdAt=created_at,
                updatedAt=created_at,
            )
            store.upsert(
                "trend_reports",
                {**report.model_dump(mode="json"), "userId": user_id},
                report_date=report.reportDate,
                created_at=report.createdAt,
                status=report.status,
                user_id=user_id,
            )

        conversation = owner_b.create_conversation("Test")
        _, run = owner_b.start(conversation.id, "Draft a post")
        prompt = json.loads(owner_b._prompt(run, "Draft a post", PipelineStage(id="chief", name="Chief", role="Chief")))

        self.assertEqual(prompt["trendRadar"]["topic"], "User B trend")
        await owner_b.tasks[run.id]


if __name__ == "__main__":
    unittest.main()
