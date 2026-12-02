"""API request and response schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, field_validator


QueueItemStatus = Literal[
    "queued",
    "draft",
    "blocked",
    "dry_run_passed",
    "approved",
    "posted",
    "skipped",
    "rejected",
    "failed",
    "dry_run_completed",
    "publishing",
    "publish_unknown",
]
QueueItemRisk = Literal["low", "medium", "high"]
PostPillar = Literal["cases", "errors", "breakdowns", "mini_guides", "personal_experience"]
CtaType = Literal["checklist", "audit", "consultation", "template", "case_study", "newsletter", "none"]
RunMode = Literal["dry_run", "publish"]
RunStatus = Literal["queued", "running", "completed", "failed", "cancelled", "blocked", "unknown"]
ArtifactType = Literal["log", "screenshot", "trace"]


def valid_target_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return bool(parsed.scheme in {"http", "https"} and parsed.hostname
                    and not any(character.isspace() for character in value)
                    and (parsed.port is None or 0 < parsed.port <= 65535))
    except ValueError:
        return False


class TargetUrlRequest(BaseModel):
    targetUrl: str | None = Field(default=None, max_length=2000)

    @field_validator("targetUrl")
    @classmethod
    def validate_target_url(cls, value: str | None) -> str | None:
        if value is not None and not valid_target_url(value):
            raise ValueError("Target URL must be an absolute http(s) URL.")
        return value


class ReconcilePublishRequest(BaseModel):
    outcome: Literal["posted", "not_posted"]


class HealthResponse(BaseModel):
    status: str
    version: str
    time: datetime


class AuthSessionResponse(BaseModel):
    authenticated: bool
    passwordAccepted: bool = False
    user: "UserProfile | None" = None


class PasswordLoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


class UserProfile(BaseModel):
    id: str
    xUserId: str
    username: str
    name: str


class XAccountResponse(BaseModel):
    id: str
    xUserId: str
    username: str
    name: str
    status: Literal["active", "reauthorization_required"]
    connectedAt: datetime


class WarmupScrollRange(BaseModel):
    min: int
    max: int


class PublicSettingsResponse(BaseModel):
    dryRun: bool
    postingEnabled: bool
    logsDir: str
    minPostIntervalMinutes: int
    nextPublishAllowedAt: datetime | None = None
    xOAuthConfigured: bool


class ValidationResult(BaseModel):
    valid: bool
    textLength: int
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class QualityResult(ValidationResult):
    qualityScore: int = Field(default=0, ge=0, le=100)
    pillar: PostPillar | None = None
    ctaType: CtaType | None = None
    utmUrl: str | None = None


class QueueItem(BaseModel):
    id: str
    text: str
    textLength: int
    status: QueueItemStatus
    risk: QueueItemRisk
    source: str
    pillar: PostPillar | None = None
    ctaType: CtaType | None = None
    targetUrl: str | None = None
    utmCampaign: str | None = None
    utmContent: str | None = None
    utmUrl: str | None = None
    qualityScore: int | None = Field(default=None, ge=0, le=100)
    createdAt: datetime | None = None
    updatedAt: datetime | None = None
    scheduledFor: datetime | None = None
    approvedAt: datetime | None = None
    postedAt: datetime | None = None
    dryRunId: str | None = None
    notes: str = ""
    userId: str | None = None
    xAccountId: str | None = None


class QueueListResponse(BaseModel):
    items: list[QueueItem]
    total: int


class QueueItemDetail(QueueItem):
    validation: ValidationResult
    quality: QualityResult | None = None
    runs: list["RunRecord"] = Field(default_factory=list)


class ValidatePostRequest(BaseModel):
    text: str = Field(default="", max_length=2000)


class CreateQueueItemRequest(TargetUrlRequest):
    text: str = Field(default="", max_length=2000)
    pillar: PostPillar | None = None
    ctaType: CtaType | None = None
    utmCampaign: str | None = Field(default=None, max_length=200)
    utmContent: str | None = Field(default=None, max_length=200)
    notes: str = Field(default="", max_length=2000)
    scheduledFor: datetime | None = None
    xAccountId: str | None = None


class CreateQueueItemResponse(BaseModel):
    id: str
    status: QueueItemStatus


class UpdateQueueItemRequest(TargetUrlRequest):
    text: str | None = Field(default=None, max_length=2000)
    pillar: PostPillar | None = None
    ctaType: CtaType | None = None
    utmCampaign: str | None = Field(default=None, max_length=200)
    utmContent: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)
    scheduledFor: datetime | None = None
    xAccountId: str | None = None


class Artifact(BaseModel):
    id: str
    type: ArtifactType
    name: str
    sizeBytes: int
    createdAt: datetime | None = None
    downloadUrl: str


class ArtifactListResponse(BaseModel):
    items: list[Artifact]


class LogEntry(BaseModel):
    level: str
    time: datetime | None = None
    message: str


class RunRecord(BaseModel):
    id: str
    queueItemId: str
    mode: RunMode
    status: RunStatus
    startedAt: datetime | None = None
    finishedAt: datetime | None = None
    message: str | None = None
    qualityScore: int | None = Field(default=None, ge=0, le=100)
    artifacts: list[Artifact] = Field(default_factory=list)
    userId: str | None = None
    xAccountId: str | None = None


class RunListResponse(BaseModel):
    items: list[RunRecord]
    total: int


class RunDetail(RunRecord):
    logs: list[LogEntry] = Field(default_factory=list)


class StartRunRequest(BaseModel):
    queueItemId: str


class StartPublishRequest(StartRunRequest):
    confirm: bool = False
    expectedUpdatedAt: datetime | None = None


class StartRunResponse(BaseModel):
    runId: str
    status: RunStatus


class AgentCapabilities(BaseModel):
    canCreateDraft: bool
    canDryRun: bool
    canPublish: bool
    publishBlockedReason: str | None = None
    queueStorage: str
    requiresHumanApprovalForPublish: bool


class AgentProposalRequest(TargetUrlRequest):
    text: str = Field(default="", max_length=2000)
    pillar: PostPillar | None = None
    ctaType: CtaType | None = None
    utmCampaign: str | None = Field(default=None, max_length=200)
    utmContent: str | None = Field(default=None, max_length=200)
    sourcePrompt: str | None = Field(default=None, max_length=2000)


class DraftProposal(BaseModel):
    proposalId: str
    text: str
    validation: QualityResult
    recommendedAction: Literal["create_draft", "revise", "block"]


class CreateAgentDraftRequest(TargetUrlRequest):
    text: str = Field(default="", max_length=2000)
    pillar: PostPillar | None = None
    ctaType: CtaType | None = None
    utmCampaign: str | None = Field(default=None, max_length=200)
    utmContent: str | None = Field(default=None, max_length=200)
    sourcePrompt: str | None = Field(default=None, max_length=2000)
    reviewRequired: bool = True


class AgentDraftResponse(BaseModel):
    id: str
    status: QueueItemStatus
    validation: QualityResult


class AgentPublishRequest(BaseModel):
    queueItemId: str
    confirm: bool = False
    approvalNote: str | None = Field(default=None, max_length=1000)


class AgentPublishDecision(BaseModel):
    allowed: bool
    reason: str | None = None
    requiredActions: list[str] = Field(default_factory=list)
    runId: str | None = None
    status: RunStatus | None = None


PipelineRunStatus = Literal["queued", "running", "completed", "failed", "interrupted"]
PipelineStageStatus = Literal["pending", "running", "completed", "failed"]
ChatRole = Literal["user", "assistant"]


class Conversation(BaseModel):
    id: str
    userId: str
    sessionNumber: int = Field(ge=1)
    title: str
    createdAt: datetime
    updatedAt: datetime
    deletedAt: datetime | None = None


class ChatMessage(BaseModel):
    id: str
    userId: str
    conversationId: str
    role: ChatRole
    content: str = Field(max_length=4000)
    createdAt: datetime
    pipelineRunId: str | None = None


class PipelineArtifact(BaseModel):
    type: Literal["source", "agent_output"] = "source"
    title: str
    url: str | None = None
    publishedAt: str | None = None
    summary: str = ""


TrendReportStatus = Literal["running", "completed", "failed", "insufficient_data"]
TrendSourcePlatform = Literal["reddit", "x", "web"]


class TrendSource(BaseModel):
    platform: TrendSourcePlatform
    title: str = Field(max_length=300)
    url: str
    publishedAt: str | None = None
    summary: str = Field(default="", max_length=800)


class TrendMoodCluster(BaseModel):
    label: str = Field(max_length=100)
    description: str = Field(max_length=500)


class TrendXSignal(BaseModel):
    postsCount: int = Field(default=0, ge=0)
    engagement: int = Field(default=0, ge=0)
    query: str = ""
    availability: Literal["available", "unavailable"] | None = None
    countMode: Literal["total", "sample"] = "sample"
    recentPosts: int | None = None
    previousPosts: int | None = None


class XRadarSignal(BaseModel):
    id: str
    source: Literal["news", "trends", "watch", "search", "stream", "powerstream", "activity_news", "activity_trend"]
    title: str
    observedAt: datetime
    summary: str = ""
    url: str | None = None
    postIds: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    woeid: int | None = None
    postsCount: int | None = None
    recentPosts: int | None = None
    previousPosts: int | None = None
    reactions: int | None = None
    reactionsPerHour: float | None = None
    publishedAt: datetime | None = None
    location: str | None = None


class XRadarFeed(BaseModel):
    enabled: bool = False
    pollingEnabled: bool = False
    streamEnabled: bool = False
    streamMode: Literal["filtered", "powerstream"] = "filtered"
    activityEnabled: bool = False
    updatedAt: datetime | None = None
    budgetMilliUsd: int = 0
    reservedMilliUsd: int = 0
    topics: list[XRadarSignal] = Field(default_factory=list)
    posts: list[XRadarSignal] = Field(default_factory=list)
    events: list[XRadarSignal] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class TrendOpportunity(BaseModel):
    audience: str = Field(default="", max_length=300)
    offer: str = Field(default="", max_length=500)
    revenueModel: str = Field(default="", max_length=300)
    validationSteps: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)


class TrendRadarRunRequest(BaseModel):
    query: str = Field(default="", max_length=600)


class TrendReport(BaseModel):
    id: str
    userId: str = Field(min_length=1)
    reportDate: str
    status: TrendReportStatus = "running"
    focusQuery: str = ""
    windowHours: int | None = None
    providerCounts: dict[str, int | None] = Field(default_factory=dict)
    topic: str = ""
    summary: str = ""
    whyItRose: list[str] = Field(default_factory=list)
    precursors: list[str] = Field(default_factory=list)
    moodClusters: list[TrendMoodCluster] = Field(default_factory=list)
    confidence: Literal["high", "medium", "low"] = "low"
    sources: list[TrendSource] = Field(default_factory=list)
    xSignal: TrendXSignal = Field(default_factory=TrendXSignal)
    opportunity: TrendOpportunity = Field(default_factory=TrendOpportunity)
    warnings: list[str] = Field(default_factory=list)
    pipelineContext: str = ""
    error: str | None = None
    createdAt: datetime
    updatedAt: datetime


class TrendReportListResponse(BaseModel):
    items: list[TrendReport] = Field(default_factory=list)
    total: int = 0


class PostCandidate(BaseModel):
    id: str
    text: str = Field(max_length=4000)
    score: int = Field(ge=0, le=100)
    rationale: str = ""
    warnings: list[str] = Field(default_factory=list)


class PipelineAgentConfig(BaseModel):
    """Editable operator-facing configuration for one fixed pipeline stage."""

    id: str
    sequence: int = Field(ge=1, le=20)
    name: str = Field(min_length=1, max_length=80)
    russianName: str = Field(min_length=1, max_length=120)
    role: str = Field(min_length=1, max_length=240)
    description: str = Field(min_length=1, max_length=600)
    instructions: str = Field(min_length=1, max_length=6000)
    usesWebSearch: bool = False
    updatedAt: datetime


class UpdatePipelineAgentRequest(BaseModel):
    """The mutable subset of a pipeline agent configuration."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    russianName: str = Field(min_length=1, max_length=120)
    role: str = Field(min_length=1, max_length=240)
    description: str = Field(min_length=1, max_length=600)
    instructions: str = Field(min_length=1, max_length=6000)


class PipelineUsage(BaseModel):
    """Measured model usage and the applicable local price snapshot for one run or stage."""

    model: str = ""
    inputTokens: int = Field(default=0, ge=0)
    cachedInputTokens: int = Field(default=0, ge=0)
    outputTokens: int = Field(default=0, ge=0)
    reasoningTokens: int = Field(default=0, ge=0)
    webSearchCalls: int = Field(default=0, ge=0)
    pricingAvailable: bool = False
    inputCostUsd: float = Field(default=0, ge=0)
    outputCostUsd: float = Field(default=0, ge=0)
    webSearchCostUsd: float = Field(default=0, ge=0)
    totalCostUsd: float = Field(default=0, ge=0)


class PipelineStage(BaseModel):
    id: str
    name: str
    role: str
    russianName: str = ""
    description: str = ""
    instructions: str = ""
    sequence: int = 0
    usesWebSearch: bool = False
    status: PipelineStageStatus = "pending"
    summary: str = ""
    output: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    artifacts: list[PipelineArtifact] = Field(default_factory=list)
    usage: PipelineUsage = Field(default_factory=PipelineUsage)
    startedAt: datetime | None = None
    finishedAt: datetime | None = None
    error: str | None = None


class ProductBrief(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=2000)
    audience: str = Field(default="", max_length=1000)
    offer: str = Field(default="", max_length=1000)
    cta: str = Field(default="", max_length=300)
    targetUrl: HttpUrl | None = None
    guidance: str = Field(default="", max_length=2000)


class CatalogProduct(ProductBrief):
    id: str
    userId: str
    updatedAt: datetime


class PipelineRun(BaseModel):
    id: str
    userId: str
    conversationId: str
    messageId: str
    customPrompt: str | None = None
    product: CatalogProduct | None = None
    status: PipelineRunStatus = "queued"
    progress: int = Field(default=0, ge=0, le=100)
    stages: list[PipelineStage]
    candidates: list[PostCandidate] = Field(default_factory=list)
    finalRecommendation: str = ""
    usage: PipelineUsage = Field(default_factory=PipelineUsage)
    createdAt: datetime
    updatedAt: datetime
    completedAt: datetime | None = None


class ConversationDetail(Conversation):
    messages: list[ChatMessage] = Field(default_factory=list)
    runs: list[PipelineRun] = Field(default_factory=list)


class ConversationSummary(Conversation):
    lastMessagePreview: str = ""
    lastRunStatus: PipelineRunStatus | None = None


class ConversationListResponse(BaseModel):
    items: list[ConversationSummary] = Field(default_factory=list)
    total: int = 0


class CreateConversationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="Новый AI-диалог", min_length=1, max_length=120)


class CreateConversationResponse(BaseModel):
    id: str
    sessionNumber: int


class CreateChatMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    customPrompt: str | None = Field(default=None, max_length=6000)
    productId: str | None = Field(default=None, min_length=1, max_length=100)


class StartPipelineResponse(BaseModel):
    messageId: str
    pipelineRunId: str


class CreatePipelineDraftRequest(TargetUrlRequest):
    model_config = ConfigDict(extra="forbid")

    candidateId: str
    pillar: PostPillar | None = None
    ctaType: CtaType | None = None
    utmCampaign: str | None = Field(default=None, max_length=200)
    utmContent: str | None = Field(default=None, max_length=200)


class CreatePipelineDraftResponse(BaseModel):
    id: str
    status: QueueItemStatus
