"""Durable, human-gated content drafting pipeline for AI Studio."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from threading import RLock
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from pydantic import BaseModel, Field

from src.api.schemas import (
    ChatMessage,
    Conversation,
    ConversationDetail,
    ConversationSummary,
    PipelineArtifact,
    PipelineAgentConfig,
    PipelineRun,
    PipelineStage,
    PipelineUsage,
    PostCandidate,
    TrendReport,
    UpdatePipelineAgentRequest,
)
from src.config import Settings
from src.database import PostgresStore
from src.services.product_catalog import ProductCatalog
from src.services.queue_service import QueueService, validate_post_text
from src.services.trend_radar import TrendReportStore


DEFAULT_AGENT_CONFIGS = (
    {
        "id": "trend_research",
        "sequence": 1,
        "name": "Trend Researcher",
        "russianName": "Аналитик трендов",
        "role": "Проверяет публичный контекст и источники",
        "description": "Собирает проверяемые сигналы и источники для дальнейшей работы команды.",
        "instructions": "Изучи только публично доступный контекст задачи. Выдели свежие, релевантные сигналы, "
        "проверь происхождение фактов и передай ссылки с краткими выводами. Не делай выводов без источника.",
        "usesWebSearch": True,
    },
    {
        "id": "strategy",
        "sequence": 2,
        "name": "Content Strategist",
        "russianName": "Контент-стратег",
        "role": "Определяет угол, аудиторию и CTA",
        "description": "Превращает исходную задачу и исследование в ясный редакционный план.",
        "instructions": "Сформулируй один понятный угол материала для экспертной B2B-аудитории. Определи полезный "
        "тезис, аудиторию, доказательства и уместный CTA. Используй только контекст из предыдущих этапов.",
        "usesWebSearch": False,
    },
    {
        "id": "ghostwriter",
        "sequence": 3,
        "name": "Ghostwriter",
        "russianName": "Автор черновиков",
        "role": "Готовит три оригинальных варианта",
        "description": "Пишет несколько самостоятельных вариантов поста по утверждённой стратегии.",
        "instructions": "Подготовь три оригинальных коротких варианта поста по стратегии. Каждый вариант должен быть "
        "самодостаточным, конкретным, полезным и укладываться в лимит X. Не добавляй неподтверждённые факты.",
        "usesWebSearch": False,
    },
    {
        "id": "hook_editor",
        "sequence": 4,
        "name": "Hook Editor",
        "russianName": "Редактор первой строки",
        "role": "Усиливает ясность первого абзаца",
        "description": "Проверяет, что начало поста понятно, конкретно и оправдывает внимание читателя.",
        "instructions": "Отредактируй начало каждого варианта: быстро назови тему, убери двусмысленность и общие слова. "
        "Сохрани смысл, тон и проверяемость исходного текста.",
        "usesWebSearch": False,
    },
    {
        "id": "brand_editor",
        "sequence": 5,
        "name": "Brand & Clarity Editor",
        "russianName": "Редактор тона и ясности",
        "role": "Приводит текст к тону бренда",
        "description": "Выравнивает язык, структуру и пользу текста без маркетинговых обещаний.",
        "instructions": "Сделай текст ясным, спокойным и профессиональным. Убери клише, преувеличения и лишние слова; "
        "сохрани факты, полезный вывод и естественный язык.",
        "usesWebSearch": False,
    },
    {
        "id": "fact_policy",
        "sequence": 6,
        "name": "Fact & Policy Reviewer",
        "russianName": "Проверяющий факты и правила",
        "role": "Проверяет факты, риски и правила",
        "description": "Отмечает неподтверждённые утверждения, риски и нарушения редакционных ограничений.",
        "instructions": "Проверь утверждения на соответствие переданным источникам и контексту. Отметь риски, "
        "неподтверждённые формулировки и несоответствия ограничениям. Не выдумывай подтверждения.",
        "usesWebSearch": False,
    },
    {
        "id": "chief",
        "sequence": 7,
        "name": "Chief Agent",
        "russianName": "Главный редактор",
        "role": "Собирает итог и рекомендации",
        "description": "Сводит работу команды в понятную рекомендацию для ручного выбора черновика.",
        "instructions": "Сравни варианты и замечания предыдущих этапов. Дай короткую обоснованную рекомендацию, "
        "не публикуй текст и не выдавай неподтверждённые утверждения за факты.",
        "usesWebSearch": False,
    },
)


# This guidance is applied at runtime instead of being copied into editable agent
# configurations. That keeps the creative standards consistent for every run
# while preserving an operator's stage-specific instructions.
VIRAL_WRITING_STAGE_IDS = frozenset({"strategy", "ghostwriter", "hook_editor", "brand_editor", "chief"})

VIRAL_WRITING_GUIDANCE = """
Use the Philosophical Post framework as an ethical editorial lens. Its purpose is
to articulate a real audience tension clearly and memorably, not to manipulate,
pressure, or manufacture engagement.

First identify the available context: domain expertise, audience pain point,
unique observation, intended belief or behavior shift, personal connection,
resonant examples or metaphors, and desired tone. When an item is absent, state
the smallest useful follow-up question in output.contextQuestions rather than
inventing it. This pipeline is single-pass, so continue with clearly labelled
assumptions when there is enough context to draft.

For the three draft archetypes, use one distinct archetype per candidate:
- The Patient Observer validates a struggle before offering measured hope. It
  can move through time or accumulated effort and turns toward an insight that
  arrives gradually or all at once.
- The Dramatic Prophet uses vivid, non-violent metaphor and intensity to invite
  a reset of perspective. Never urge real-world destruction, reckless action,
  hostility, or coercion.
- The Quiet Devastator makes a plain observation or comparison that exposes a
  larger tension, then ends with a restrained, lingering reflection. It gives
  no prescription.

Every candidate needs a concrete hook, tension, escalation or comparison, a
clear turn (for example, "but", "then", or "yet"), and a resolution or
reflection. Address the reader directly only where it sounds natural. Prefer
plain language, short paragraphs, one original memorable phrase, and enough
specificity to be useful while leaving room for honest reader interpretation.

Do not promise virality, exploit vulnerability, use artificial urgency,
engagement bait, in-group/out-group pressure, emojis, hashtags, citations in
the post text, unsupported claims, or appeals to authority. Facts still need
supporting source artifacts for the review stage.

The application contract takes precedence over long-form examples of this
framework: return at most three original, X-ready candidates, each no more than
280 weighted characters on X (CJK and emoji count as 2 and links as 23). Do not truncate posts.
""".strip()

VIRAL_WRITING_STAGE_GUIDANCE = {
    "strategy": "Map the available context into one editorial angle and identify the audience tension, desired shift, and best-fitting archetype.",
    "ghostwriter": "Return exactly three concise candidates: one Patient Observer, one Dramatic Prophet, and one Quiet Devastator.",
    "hook_editor": "Ensure each opening earns attention through a clear human tension, not sensationalism, ambiguity, or engagement bait.",
    "brand_editor": "Preserve the archetype distinction while removing cliches, coercive language, exaggeration, and unsupported certainty.",
    "chief": "Recommend the candidate that best fits the stated audience and desired shift; explain the editorial fit without claiming it will perform virally.",
}
TERMINAL_STATES = {"completed", "failed", "interrupted"}

# Standard API prices per token, captured on 2026-07-24. Keep unknown model IDs
# measurable, but do not invent a dollar value for them.
MODEL_PRICING_USD = {
    "gpt-5.6-luna": {"input": 1 / 1_000_000, "cached_input": 0.10 / 1_000_000, "output": 6 / 1_000_000},
}
WEB_SEARCH_CALL_COST_USD = 10 / 1_000


class StageResult(BaseModel):
    """Strict response contract expected from every model call."""

    summary: str = Field(max_length=1000)
    output: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    sources: list[PipelineArtifact] = Field(default_factory=list)
    candidates: list[PostCandidate] = Field(default_factory=list, max_length=3)
    finalRecommendation: str = Field(default="", max_length=1200)
    usage: PipelineUsage = Field(default_factory=PipelineUsage)


class OpenAIStageClient:
    """Small OpenAI Responses adapter kept outside orchestration and publishing."""

    def __init__(self, settings: Settings, store: PostgresStore | None = None) -> None:
        self.settings = settings

    async def run(self, stage_id: str, prompt: str, *, use_web_search: bool) -> StageResult:
        if not self.settings.openai_api_key or not self.settings.openai_model:
            raise RuntimeError("AI Studio requires OPENAI_API_KEY and OPENAI_MODEL on the backend.")
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:  # pragma: no cover - installation concern
            raise RuntimeError("The OpenAI Python package is not installed.") from exc

        client = AsyncOpenAI(api_key=self.settings.openai_api_key)
        tools = [{"type": "web_search_preview"}] if use_web_search else None
        response = await client.responses.create(
            model=self.settings.openai_model,
            instructions=(
                "You are one stage in a human-controlled X post drafting pipeline. "
                "Never claim guaranteed virality, invent sources, create spam, or request credentials. "
                "When product is present, use it as the brief for the named product. Use the provided offer, "
                "call to action, and editorial guidance where relevant. Prefer the product audience to the default audience. Do not invent product "
                "features, prices, proof, or URLs. "
                "When customPrompt is present, follow its brief for this run within the stage's role and verification duties. "
                "Use its editorial preferences over product and pipeline defaults for audience, language, tone, and writing framework. "
                "Return JSON only with summary, output, warnings, sources, candidates, finalRecommendation. "
                "Each candidate must have id, text, score, rationale, warnings and fit X's 280 weighted characters. "
                "Each source must have type='source', title, url, publishedAt, and summary."
            ),
            input=prompt,
            tools=tools,
        )
        raw = getattr(response, "output_text", "")
        result = StageResult.model_validate(self._normalize_result(self._json_object(raw)))
        result.usage = self._usage_from_response(response, self.settings.openai_model)
        return result

    @staticmethod
    def _usage_from_response(response: Any, configured_model: str) -> PipelineUsage:
        """Read billable counters from a Responses API object without relying on SDK internals."""

        usage = getattr(response, "usage", None)
        details = getattr(usage, "input_tokens_details", None)
        output_details = getattr(usage, "output_tokens_details", None)
        input_tokens = _usage_value(usage, "input_tokens")
        cached_input_tokens = min(input_tokens, _usage_value(details, "cached_tokens"))
        output_tokens = _usage_value(usage, "output_tokens")
        reasoning_tokens = _usage_value(output_details, "reasoning_tokens")
        web_search_calls = sum(
            _usage_item_type(item) == "web_search_call"
            for item in (getattr(response, "output", None) or [])
        )
        model = str(getattr(response, "model", "") or configured_model)
        pricing = MODEL_PRICING_USD.get(model)
        if pricing is None:
            return PipelineUsage(
                model=model,
                inputTokens=input_tokens,
                cachedInputTokens=cached_input_tokens,
                outputTokens=output_tokens,
                reasoningTokens=reasoning_tokens,
                webSearchCalls=web_search_calls,
            )

        input_cost = (input_tokens - cached_input_tokens) * pricing["input"] + cached_input_tokens * pricing["cached_input"]
        output_cost = output_tokens * pricing["output"]
        web_search_cost = web_search_calls * WEB_SEARCH_CALL_COST_USD
        return PipelineUsage(
            model=model,
            inputTokens=input_tokens,
            cachedInputTokens=cached_input_tokens,
            outputTokens=output_tokens,
            reasoningTokens=reasoning_tokens,
            webSearchCalls=web_search_calls,
            pricingAvailable=True,
            inputCostUsd=round(input_cost, 8),
            outputCostUsd=round(output_cost, 8),
            webSearchCostUsd=round(web_search_cost, 8),
            totalCostUsd=round(input_cost + output_cost + web_search_cost, 8),
        )

    @staticmethod
    def _json_object(value: str) -> dict[str, Any]:
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", value.strip(), flags=re.IGNORECASE)
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise RuntimeError("The model did not return a valid structured response.") from exc
        if not isinstance(parsed, dict):
            raise RuntimeError("The model response must be a JSON object.")
        return parsed

    @staticmethod
    def _normalize_result(raw: dict[str, Any]) -> dict[str, Any]:
        """Keep a strict internal schema while tolerating harmless JSON shape drift."""
        normalized = dict(raw)
        normalized["summary"] = str(normalized.get("summary") or "")[:1000]
        output = normalized.get("output", {})
        if not isinstance(output, dict):
            normalized["output"] = {"text": str(output)}

        recommendation = normalized.get("finalRecommendation", "")
        if isinstance(recommendation, dict):
            normalized["finalRecommendation"] = str(
                recommendation.get("recommendation")
                or recommendation.get("reason")
                or recommendation.get("summary")
                or recommendation.get("text")
                or json.dumps(recommendation, ensure_ascii=False)
            )
        elif recommendation is None:
            normalized["finalRecommendation"] = ""
        normalized["finalRecommendation"] = str(normalized.get("finalRecommendation") or "")[:1200]

        candidates = normalized.get("candidates", [])
        if isinstance(candidates, list):
            normalized_candidates: list[dict[str, Any]] = []
            for index, candidate in enumerate(candidates[:3], start=1):
                if isinstance(candidate, str):
                    candidate = {"id": f"candidate-{index}", "text": candidate, "score": 70}
                elif isinstance(candidate, dict):
                    candidate = dict(candidate)
                else:
                    continue

                try:
                    score = int(candidate.get("score", 70))
                except (TypeError, ValueError):
                    score = 70
                score = score * 10 if 0 <= score <= 10 else score
                text = str(candidate.get("text") or candidate.get("post") or "")
                warnings = candidate.get("warnings") or []
                if not isinstance(warnings, list):
                    warnings = [str(warnings)]
                warnings = [str(warning) for warning in warnings]
                if not validate_post_text(text).valid or len(text) > 4000:
                    continue
                    warnings.append("Вариант сокращён до лимита X в 280 символов.")
                normalized_candidates.append(
                    {
                        "id": str(candidate.get("id") or candidate.get("candidateId") or f"candidate-{index}"),
                        "text": text,
                        "score": max(0, min(100, score)),
                        "rationale": str(candidate.get("rationale") or ""),
                        "warnings": warnings,
                    }
                )
            normalized["candidates"] = normalized_candidates
        return normalized


class PipelineStore:
    """PostgreSQL persistence for pipeline conversations and runs."""

    def __init__(self, store: PostgresStore, user_id: str) -> None:
        if not user_id or not user_id.strip():
            raise ValueError("A non-empty user_id is required for pipeline state")
        self.store = store
        self.user_id = user_id
        self._lock = RLock()

    def save_conversation(self, item: Conversation) -> None:
        self.store.upsert(
            "conversations", item.model_dump(mode="json"), session_number=item.sessionNumber,
            updated_at=item.updatedAt, deleted_at=item.deletedAt, user_id=self.user_id,
        )

    def save_message(self, item: ChatMessage) -> None:
        self.store.upsert(
            "chat_messages", item.model_dump(mode="json"), conversation_id=item.conversationId,
            created_at=item.createdAt, user_id=self.user_id,
        )

    def save_run(self, item: PipelineRun) -> None:
        self.store.upsert(
            "pipeline_runs", item.model_dump(mode="json"), conversation_id=item.conversationId,
            updated_at=item.updatedAt, status=item.status, user_id=self.user_id,
        )

    def save_agent_config(self, item: PipelineAgentConfig) -> None:
        record_id = self._agent_config_record_id(item.id)
        self.store.upsert(
            "pipeline_agent_configs",
            {
                **item.model_dump(mode="json"),
                "id": record_id,
                "agentId": item.id,
                "userId": self.user_id,
            },
            updated_at=item.updatedAt,
            user_id=self.user_id,
        )

    def agent_configs(self) -> list[PipelineAgentConfig]:
        overrides = {
            item.id: item
            for raw in self.store.list("pipeline_agent_configs", order_by="id", user_id=self.user_id)
            if (item := self._agent_config_from_row(raw))
        }
        template_updated_at = datetime(1970, 1, 1, tzinfo=timezone.utc)
        configs = [
            overrides.get(raw["id"], PipelineAgentConfig(**raw, updatedAt=template_updated_at))
            for raw in DEFAULT_AGENT_CONFIGS
        ]
        return sorted(configs, key=lambda item: item.sequence)

    def agent_config(self, agent_id: str) -> PipelineAgentConfig | None:
        raw = self.store.get(
            "pipeline_agent_configs",
            self._agent_config_record_id(agent_id),
            user_id=self.user_id,
        )
        if raw:
            return self._agent_config_from_row(raw)
        template = next((item for item in DEFAULT_AGENT_CONFIGS if item["id"] == agent_id), None)
        return PipelineAgentConfig(**template, updatedAt=datetime(1970, 1, 1, tzinfo=timezone.utc)) if template else None

    def _agent_config_record_id(self, agent_id: str) -> str:
        return f"pipeline-agent-config:{self.user_id}:{agent_id}"

    @staticmethod
    def _agent_config_from_row(raw: dict[str, Any]) -> PipelineAgentConfig:
        return PipelineAgentConfig.model_validate({**raw, "id": raw.get("agentId", raw["id"])})

    def get_conversation(self, conversation_id: str) -> Conversation | None:
        return self._conversations().get(conversation_id)

    def get_conversation_by_number(self, session_number: int) -> Conversation | None:
        return next(
            (item for item in self._conversations().values() if item.sessionNumber == session_number),
            None,
        )

    def get_run(self, run_id: str) -> PipelineRun | None:
        return self.runs().get(run_id)

    def detail(self, conversation_id: str) -> ConversationDetail | None:
        conversation = self.get_conversation(conversation_id)
        if conversation is None:
            return None
        messages = [m for m in self.messages().values() if m.conversationId == conversation_id]
        runs = [r for r in self.runs().values() if r.conversationId == conversation_id]
        return ConversationDetail(
            **conversation.model_dump(),
            messages=sorted(messages, key=lambda item: item.createdAt),
            runs=sorted(runs, key=lambda item: item.createdAt, reverse=True),
        )

    def list_conversations(self, limit: int, offset: int) -> tuple[list[ConversationSummary], int]:
        conversations = self._conversations()
        messages = self.messages()
        runs = self.runs()
        summaries: list[ConversationSummary] = []
        for conversation in conversations.values():
            conversation_messages = [item for item in messages.values() if item.conversationId == conversation.id]
            conversation_runs = [item for item in runs.values() if item.conversationId == conversation.id]
            latest_message = max(conversation_messages, key=lambda item: item.createdAt, default=None)
            latest_run = max(conversation_runs, key=lambda item: item.updatedAt, default=None)
            preview = " ".join((latest_message.content if latest_message else "").split())[:160]
            summaries.append(
                ConversationSummary(
                    **conversation.model_dump(),
                    lastMessagePreview=preview,
                    lastRunStatus=latest_run.status if latest_run else None,
                )
            )
        summaries.sort(key=lambda item: (item.updatedAt, item.sessionNumber), reverse=True)
        return summaries[offset : offset + limit], len(summaries)

    def mark_incomplete_as_interrupted(self) -> None:
        for run in self.runs().values():
            if run.status not in TERMINAL_STATES:
                run.status = "interrupted"
                run.updatedAt = _now()
                self.save_run(run)

    def _conversations(self) -> dict[str, Conversation]:
        return {
            item_id: item
            for item_id, item in self._all_conversations().items()
            if item.deletedAt is None
        }

    def _all_conversations(self) -> dict[str, Conversation]:
        return {
            item.id: item
            for raw in self.store.list(
                "conversations", order_by="updated_at DESC, id DESC", user_id=self.user_id
            )
            if (item := Conversation.model_validate(raw))
        }

    def messages(self) -> dict[str, ChatMessage]:
        return {
            item.id: item
            for raw in self.store.list(
                "chat_messages", order_by="created_at ASC, id ASC", user_id=self.user_id
            )
            if (item := ChatMessage.model_validate(raw))
        }

    def runs(self) -> dict[str, PipelineRun]:
        return {
            item.id: item
            for raw in self.store.list(
                "pipeline_runs", order_by="updated_at DESC, id DESC", user_id=self.user_id
            )
            if (item := PipelineRun.model_validate(raw))
        }


class PipelineOrchestrator:
    """Runs drafting stages and deliberately has no publishing dependency."""

    def __init__(
        self,
        settings: Settings,
        store: PostgresStore,
        user_id: str,
        client: OpenAIStageClient | None = None,
    ) -> None:
        self.settings = settings
        self.user_id = user_id
        self.store = PipelineStore(store, user_id)
        self.products = ProductCatalog(store, user_id)
        self.client = client or OpenAIStageClient(settings)
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
        self.store.mark_incomplete_as_interrupted()

    def list_agent_configs(self) -> list[PipelineAgentConfig]:
        return self.store.agent_configs()

    def update_agent_config(self, agent_id: str, request: UpdatePipelineAgentRequest) -> PipelineAgentConfig:
        with self.store._lock:
            current = self.store.agent_config(agent_id)
            if current is None:
                raise ValueError("Pipeline agent was not found.")
            updated = PipelineAgentConfig(
                id=current.id,
                sequence=current.sequence,
                usesWebSearch=current.usesWebSearch,
                updatedAt=_now(),
                **request.model_dump(),
            )
            self.store.save_agent_config(updated)
            return updated

    def create_conversation(self, title: str) -> Conversation:
        with self.store._lock:
            now = _now()
            session_number = self.store.store.next_conversation_session_number(self.user_id) if self.store.store is not None else max(
                (item.sessionNumber for item in self.store._all_conversations().values()), default=0
            ) + 1
            item = Conversation(
                id=_id("conversation"),
                userId=self.user_id,
                sessionNumber=session_number,
                title=title.strip(),
                createdAt=now,
                updatedAt=now,
            )
            self.store.save_conversation(item)
            return item

    def get_conversation(self, conversation_id: str) -> ConversationDetail | None:
        return self.store.detail(conversation_id)

    def get_conversation_by_number(self, session_number: int) -> ConversationDetail | None:
        conversation = self.store.get_conversation_by_number(session_number)
        return self.store.detail(conversation.id) if conversation else None

    def list_conversations(self, limit: int, offset: int) -> tuple[list[ConversationSummary], int]:
        return self.store.list_conversations(limit, offset)

    def delete_conversation(self, conversation_id: str) -> bool:
        """Hide a session durably while retaining its PostgreSQL history."""
        with self.store._lock:
            conversation = self.store.get_conversation(conversation_id)
            if conversation is None:
                return False

            for run in self.store.runs().values():
                if run.conversationId != conversation_id:
                    continue
                task = self.tasks.pop(run.id, None)
                if task is not None and not task.done():
                    task.cancel()
                if run.status not in TERMINAL_STATES:
                    run.status = "interrupted"
                    run.completedAt = _now()
                    self._save_run(run, "run_interrupted")

            now = _now()
            conversation.deletedAt = now
            conversation.updatedAt = now
            self.store.save_conversation(conversation)
            return True

    def get_run(self, run_id: str) -> PipelineRun | None:
        run = self.store.get_run(run_id)
        if run is None or self.store.get_conversation(run.conversationId) is None:
            return None
        return run

    def start(
        self, conversation_id: str, content: str, *, custom_prompt: str | None = None, product_id: str | None = None,
    ) -> tuple[ChatMessage, PipelineRun]:
        conversation = self.store.get_conversation(conversation_id)
        if conversation is None:
            raise ValueError("Conversation was not found.")
        product = self.products.get(product_id) if product_id is not None else None
        content = content.strip()
        if not content:
            raise ValueError("Pipeline message cannot be empty.")
        now = _now()
        message = ChatMessage(
            id=_id("message"),
            userId=self.user_id,
            conversationId=conversation_id,
            role="user",
            content=content,
            createdAt=now,
        )
        configs = self.list_agent_configs()
        run = PipelineRun(
            id=_id("pipeline"),
            userId=self.user_id,
            conversationId=conversation_id,
            messageId=message.id,
            customPrompt=(custom_prompt or "").strip() or None,
            product=product,
            stages=[
                PipelineStage(
                    id=config.id,
                    name=config.name,
                    russianName=config.russianName,
                    role=config.role,
                    description=config.description,
                    instructions=config.instructions,
                    sequence=config.sequence,
                    usesWebSearch=config.usesWebSearch,
                )
                for config in configs
            ],
            createdAt=now,
            updatedAt=now,
        )
        message.pipelineRunId = run.id
        previous_messages = [
            item
            for item in self.store.messages().values()
            if item.conversationId == conversation_id and item.role == "user"
        ]
        if not previous_messages:
            conversation.title = _title_from_prompt(content)
        conversation.updatedAt = now
        self.store.save_message(message)
        self.store.save_conversation(conversation)
        self.store.save_run(run)
        self.tasks[run.id] = asyncio.create_task(self._execute(run.id, content, 0))
        return message, run

    def retry(self, run_id: str) -> PipelineRun:
        run = self.get_run(run_id)
        if run is None:
            raise ValueError("Pipeline run was not found.")
        if run.status not in {"failed", "interrupted"}:
            raise ValueError("Only failed or interrupted pipeline runs can be retried.")
        failed_index = next((index for index, stage in enumerate(run.stages) if stage.status != "completed"), None)
        if failed_index is None:
            raise ValueError("There is no incomplete pipeline stage to retry.")
        message = self._message(run.messageId)
        if message is None:
            raise ValueError("Pipeline source message was not found.")
        run.status = "queued"
        run.completedAt = None
        run.updatedAt = _now()
        run.stages[failed_index].status = "pending"
        run.stages[failed_index].error = None
        self._save_run(run, "run_queued")
        self.tasks[run.id] = asyncio.create_task(self._execute(run.id, message.content, failed_index))
        return run

    def create_draft(self, run_id: str, candidate_id: str, *, queue_service: QueueService, **metadata: Any):
        if queue_service.user_id != self.user_id:
            raise ValueError("Draft queue owner does not match pipeline owner.")
        run = self.get_run(run_id)
        if run is None or run.status != "completed":
            raise ValueError("Only a completed pipeline can create a draft.")
        candidate = next((item for item in run.candidates if item.id == candidate_id), None)
        if candidate is None:
            raise ValueError("Candidate was not found.")
        return queue_service.create_item(
            candidate.text,
            source=f"ai_studio:{run.id}",
            idempotency_key=f"queue-{uuid5(NAMESPACE_URL, json.dumps([self.user_id, run.id, candidate.id])).hex}",
            pillar=metadata.get("pillar") or "mini_guides",
            cta_type=metadata.get("cta_type") or "none",
            target_url=metadata.get("target_url"),
            utm_campaign=metadata.get("utm_campaign"),
            utm_content=metadata.get("utm_content"),
        )

    async def stream(self, run_id: str):
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.subscribers.setdefault(run_id, set()).add(queue)
        try:
            snapshot = self.get_run(run_id)
            if snapshot is None:
                return
            yield self._sse("snapshot", snapshot.model_dump(mode="json"))
            if snapshot.status in TERMINAL_STATES:
                return
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                    yield self._sse(event["type"], event["data"])
                    if event["data"].get("run", {}).get("status") in TERMINAL_STATES:
                        return
                except asyncio.TimeoutError:
                    current = self.get_run(run_id)
                    if current is None:
                        return
                    if current.status in TERMINAL_STATES:
                        yield self._sse("snapshot", current.model_dump(mode="json"))
                        return
                    yield ": keepalive\n\n"
        finally:
            self.subscribers.get(run_id, set()).discard(queue)

    async def _execute(self, run_id: str, user_message: str, start_index: int) -> None:
        run = self.get_run(run_id)
        if run is None:
            return
        run.status = "running"
        self._save_run(run, "run_started")
        for index in range(start_index, len(run.stages)):
            stage = run.stages[index]
            if stage.status == "completed":
                continue
            stage.status = "running"
            stage.startedAt = _now()
            stage.error = None
            self._save_run(run, "stage_started", {"stageId": stage.id})
            try:
                result = await self.client.run(
                    stage.id,
                    self._prompt(run, user_message, stage),
                    use_web_search=stage.usesWebSearch,
                )
            except Exception as exc:
                stage.status = "failed"
                stage.error = str(exc)
                stage.finishedAt = _now()
                run.status = "failed"
                self._save_run(run, "stage_failed", {"stageId": stage.id, "error": stage.error})
                return
            stage.status = "completed"
            stage.summary = result.summary
            stage.output = result.output
            stage.warnings = result.warnings
            stage.artifacts = result.sources
            stage.usage = result.usage
            stage.finishedAt = _now()
            if result.candidates:
                run.candidates = result.candidates[:3]
                self._save_run(run, "candidate_ready", {"stageId": stage.id, "candidates": [item.model_dump(mode="json") for item in run.candidates]})
            if result.finalRecommendation:
                run.finalRecommendation = result.finalRecommendation
            self._save_run(run, "stage_completed", {"stageId": stage.id})
        run.status = "completed"
        run.progress = 100
        run.completedAt = _now()
        self._save_run(run, "run_completed", publish=False)
        assistant = ChatMessage(
            id=_id("message"),
            userId=self.user_id,
            conversationId=run.conversationId,
            role="assistant",
            content=run.finalRecommendation or "Pipeline завершён. Выберите вариант для черновика.",
            createdAt=_now(),
            pipelineRunId=run.id,
        )
        self.store.save_message(assistant)
        conversation = self.store.get_conversation(run.conversationId)
        if conversation is not None:
            conversation.updatedAt = _now()
            self.store.save_conversation(conversation)
        self._publish(run.id, "run_completed", {"run": run.model_dump(mode="json")})

    def _save_run(
        self,
        run: PipelineRun,
        event_type: str,
        details: dict[str, Any] | None = None,
        *,
        publish: bool = True,
    ) -> None:
        run.updatedAt = _now()
        run.progress = round(100 * sum(stage.status == "completed" for stage in run.stages) / len(run.stages))
        run.usage = _aggregate_usage(stage.usage for stage in run.stages)
        self.store.save_run(run)
        if publish:
            self._publish(run.id, event_type, {"run": run.model_dump(mode="json"), **(details or {})})

    def _publish(self, run_id: str, event_type: str, data: dict[str, Any]) -> None:
        for queue in self.subscribers.get(run_id, set()):
            queue.put_nowait({"type": event_type, "data": data})

    def _message(self, message_id: str) -> ChatMessage | None:
        return self.store.messages().get(message_id)

    def _prompt(self, run: PipelineRun, message: str, stage: PipelineStage) -> str:
        completed = [
            {"stage": item.id, "summary": item.summary, "output": item.output, "warnings": item.warnings}
            for item in run.stages
            if item.status == "completed"
        ]
        trend_report = self._latest_fresh_trend_report()
        trend_context: dict[str, Any] = {
            "available": False,
            "message": "Свежий отчёт Радара трендов недоступен; не выдавай устаревший контекст за текущий тренд.",
        }
        if trend_report:
            try:
                trend_context = {"available": True, **json.loads(trend_report.pipelineContext)}
            except json.JSONDecodeError:
                trend_context = {"available": True, "topic": trend_report.topic, "summary": trend_report.summary}
        return json.dumps(
            {
                "stage": stage.id,
                "role": stage.name,
                "stageInstructions": stage.instructions,
                "viralWritingGuidance": (
                    {
                        "framework": VIRAL_WRITING_GUIDANCE,
                        "stageFocus": VIRAL_WRITING_STAGE_GUIDANCE[stage.id],
                    }
                    if stage.id in VIRAL_WRITING_STAGE_IDS
                    else None
                ),
                "operatorMessage": message,
                "customPrompt": run.customPrompt,
                "product": (
                    run.product.model_dump(mode="json", exclude={"id", "userId", "updatedAt"}) if run.product else None
                ),
                "language": "Russian unless the operator message is clearly another language",
                "defaultAudience": "expert B2B",
                "previousStages": completed,
                "trendRadar": trend_context,
                "limits": {"candidateCount": 3, "maxPostCharacters": 280, "maxRevisionCycles": 1},
            },
            ensure_ascii=False,
        )

    def _latest_fresh_trend_report(self) -> TrendReport | None:
        return TrendReportStore(self.store.store, self.user_id).latest_fresh(self.settings.trend_radar_timezone)

    @staticmethod
    def _sse(event_type: str, data: dict[str, Any]) -> str:
        return f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _usage_value(value: Any, field: str) -> int:
    """Read an integer field from an SDK object or a dict and normalize invalid values."""

    raw = value.get(field) if isinstance(value, dict) else getattr(value, field, 0)
    try:
        return max(0, int(raw or 0))
    except (TypeError, ValueError):
        return 0


def _usage_item_type(item: Any) -> str:
    return str(item.get("type", "") if isinstance(item, dict) else getattr(item, "type", ""))


def _aggregate_usage(usages: Any) -> PipelineUsage:
    items = [item for item in usages if item.model]
    if not items:
        return PipelineUsage()
    model_names = {item.model for item in items}
    input_tokens = sum(item.inputTokens for item in items)
    cached_input_tokens = sum(item.cachedInputTokens for item in items)
    output_tokens = sum(item.outputTokens for item in items)
    reasoning_tokens = sum(item.reasoningTokens for item in items)
    web_search_calls = sum(item.webSearchCalls for item in items)
    pricing_available = all(item.pricingAvailable for item in items)
    input_cost = sum(item.inputCostUsd for item in items)
    output_cost = sum(item.outputCostUsd for item in items)
    web_search_cost = sum(item.webSearchCostUsd for item in items)
    return PipelineUsage(
        model=items[0].model if len(model_names) == 1 else "mixed",
        inputTokens=input_tokens,
        cachedInputTokens=cached_input_tokens,
        outputTokens=output_tokens,
        reasoningTokens=reasoning_tokens,
        webSearchCalls=web_search_calls,
        pricingAvailable=pricing_available,
        inputCostUsd=round(input_cost, 8),
        outputCostUsd=round(output_cost, 8),
        webSearchCostUsd=round(web_search_cost, 8),
        totalCostUsd=round(input_cost + output_cost + web_search_cost, 8),
    )


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex}"


def _title_from_prompt(content: str) -> str:
    normalized = " ".join(content.split())
    return f"{normalized[:77].rstrip()}…" if len(normalized) > 78 else normalized
