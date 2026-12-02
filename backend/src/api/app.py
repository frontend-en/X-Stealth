"""FastAPI app for the dashboard integration."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from threading import Lock
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

from src.api.auth import DashboardAuth
from src.api.errors import api_error
from src.api.oauth_redirects import frontend_redirect_url, oauth_error_redirect_url
from src.api.schemas import (
    AgentCapabilities,
    AgentDraftResponse,
    AgentPublishDecision,
    AgentPublishRequest,
    AuthSessionResponse,
    AgentProposalRequest,
    ArtifactListResponse,
    ArtifactType,
    CreateQueueItemRequest,
    CreateQueueItemResponse,
    ConversationDetail,
    CreateChatMessageRequest,
    CreateConversationRequest,
    CreateConversationResponse,
    ConversationListResponse,
    CreatePipelineDraftRequest,
    CreatePipelineDraftResponse,
    CatalogProduct,
    PipelineAgentConfig,
    ProductBrief,
    UpdatePipelineAgentRequest,
    PipelineRun,
    PasswordLoginRequest,
    StartPipelineResponse,
    CreateAgentDraftRequest,
    DraftProposal,
    HealthResponse,
    QueueItem,
    QueueItemDetail,
    QueueListResponse,
    ReconcilePublishRequest,
    RunDetail,
    RunListResponse,
    StartPublishRequest,
    StartRunRequest,
    StartRunResponse,
    UpdateQueueItemRequest,
    ValidatePostRequest,
    ValidationResult,
    TrendReport,
    TrendReportListResponse,
    TrendRadarRunRequest,
    UserProfile,
    XAccountResponse,
    XRadarFeed,
)
from src.agent.harness import AgentHarness
from src.agent.events import AgentEventWriter
from src.agent.pipeline import PipelineOrchestrator
from src.config import Settings, load_settings
from src.database import PostgresStore
from src.logging_config import setup_logging
from src.services.artifact_service import ArtifactService
from src.services.funnel_service import FunnelService
from src.services.product_catalog import ProductCatalog, ProductNotFound
from src.services.quality_service import QualityService
from src.services.queue_service import QueueService, QueueTransitionError, validate_post_text
from src.services.run_service import RunService
from src.services.settings_service import get_public_settings
from src.services.trend_radar import TrendRadarService
from src.services.x_oauth import XOAuthConfigurationError, XOAuthError, XOAuthService
from src.services.x_radar import X_ERRORS, RadarBudgetExhausted, XRadar
from src.services.x_radar_live import (
    MAX_WEBHOOK_BYTES, crc_response, poll_x_radar, store_activity, stream_x_radar, webhook_signature_valid,
)


def _cors_origins() -> list[str]:
    local_origins = {"http://127.0.0.1:5173", "http://localhost:5173"}
    configured_origins = {
        origin.strip()
        for origin in load_settings().cors_origins.split(",")
        if origin.strip()
    }
    return sorted(local_origins | configured_origins)


def _bootstrap_store(settings: Settings) -> PostgresStore:
    store = PostgresStore(settings.database_url)
    store.bootstrap()
    return store


def _application_store(application: FastAPI, settings: Settings) -> PostgresStore:
    cached = getattr(application.state, "store", None)
    if cached is not None:
        return cached
    store = _bootstrap_store(settings)
    application.state.store = store
    return store


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    settings = load_settings()
    store = _application_store(application, settings)
    tasks: list[asyncio.Task] = []
    if settings.x_bearer_token and settings.x_radar_daily_budget_usd > 0:
        radar = XRadar(settings, store)
        if settings.x_radar_poll_enabled:
            tasks.append(asyncio.create_task(poll_x_radar(radar)))
        if settings.x_radar_stream_enabled:
            tasks.append(asyncio.create_task(stream_x_radar(radar)))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="X Stealth AutoPoster API", version="0.1.0", lifespan=lifespan)


@app.exception_handler(QueueTransitionError)
async def queue_transition_error(_: Request, exc: QueueTransitionError) -> JSONResponse:
    error = api_error(409, "QUEUE_TRANSITION_BLOCKED", str(exc))
    return JSONResponse({"detail": error.detail}, status_code=error.status_code)


AUTH_COOKIE_NAME = "x_autoposter_session"
PASSWORD_GATE_COOKIE_NAME = "x_autoposter_gate"
X_ACTIVITY_PATH = "/api/v1/trend-radar/x/activity"
app.state.dashboard_auth = DashboardAuth()
app.state.pipeline_orchestrators_lock = Lock()
app.state.trend_radar_services_lock = Lock()
PUBLIC_API_PATHS = frozenset({"/api/v1/health", "/api/v1/auth/login", "/api/v1/auth/session", "/api/v1/auth/x/callback", X_ACTIVITY_PATH})
PASSWORD_GATED_API_PATHS = frozenset({"/api/v1/auth/logout", "/api/v1/auth/x/login"})

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_origin_regex=r"http://(127\.0\.0\.1|localhost):\d+",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["*"],
)


@app.middleware("http")
async def require_dashboard_session(request: Request, call_next):
    """Require the password gate and an X OAuth session for dashboard APIs."""
    if (
        request.method == "OPTIONS"
        or not request.url.path.startswith("/api/v1/")
        or request.url.path in PUBLIC_API_PATHS
    ):
        return await call_next(request)

    dashboard_auth: DashboardAuth = app.state.dashboard_auth
    if not dashboard_auth.is_valid_session(request.cookies.get(PASSWORD_GATE_COOKIE_NAME)):
        return JSONResponse(
            status_code=401,
            content={"detail": {"error": {"code": "PASSWORD_AUTH_REQUIRED", "message": "Dashboard password authentication is required.", "details": {}}}},
        )

    if request.url.path in PASSWORD_GATED_API_PATHS:
        return await call_next(request)

    settings = load_settings()
    store = _application_store(app, settings)
    user = XOAuthService(settings, store).session_user(request.cookies.get(AUTH_COOKIE_NAME))
    if user:
        request.state.current_user = user
        return await call_next(request)

    return JSONResponse(
        status_code=401,
        content={"detail": {"error": {"code": "AUTH_REQUIRED", "message": "Authentication is required.", "details": {}}}},
    )


def get_settings() -> Settings:
    settings = load_settings()
    setup_logging(settings.log_level, settings.logs_dir)
    return settings


def get_dashboard_auth() -> DashboardAuth:
    return app.state.dashboard_auth


def has_password_session(request: Request, auth: DashboardAuth) -> bool:
    return auth.is_valid_session(request.cookies.get(PASSWORD_GATE_COOKIE_NAME))


def require_password_session(request: Request, auth: DashboardAuth) -> None:
    if not has_password_session(request, auth):
        raise api_error(401, "PASSWORD_AUTH_REQUIRED", "Dashboard password authentication is required.")


def get_store(settings: Annotated[Settings, Depends(get_settings)]) -> PostgresStore:
    return _application_store(app, settings)


def get_current_user(request: Request) -> dict:
    user = getattr(request.state, "current_user", None)
    if not user:
        raise api_error(401, "AUTH_REQUIRED", "Authentication is required.")
    return user


def get_oauth_service(
    settings: Annotated[Settings, Depends(get_settings)], store: Annotated[PostgresStore, Depends(get_store)]
) -> XOAuthService:
    return XOAuthService(settings, store)


def get_queue_service(
    store: Annotated[PostgresStore, Depends(get_store)], user: Annotated[dict, Depends(get_current_user)]
) -> QueueService:
    return QueueService(store, user_id=user["id"])


def get_artifact_service(
    settings: Annotated[Settings, Depends(get_settings)],
    store: Annotated[PostgresStore, Depends(get_store)],
    user: Annotated[dict, Depends(get_current_user)],
) -> ArtifactService:
    return ArtifactService(settings, store, user["id"])


def get_quality_service() -> QualityService:
    return QualityService()


def get_funnel_service(
    store: Annotated[PostgresStore, Depends(get_store)],
    user: Annotated[dict, Depends(get_current_user)],
) -> FunnelService:
    return FunnelService(store, user["id"])


def get_run_service(
    settings: Annotated[Settings, Depends(get_settings)],
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    artifact_service: Annotated[ArtifactService, Depends(get_artifact_service)],
    store: Annotated[PostgresStore, Depends(get_store)],
    user: Annotated[dict, Depends(get_current_user)],
) -> RunService:
    return RunService(settings, queue_service, artifact_service, store=store, user_id=user["id"], oauth=XOAuthService(settings, store))


def get_agent_harness(
    settings: Annotated[Settings, Depends(get_settings)],
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    run_service: Annotated[RunService, Depends(get_run_service)],
    artifact_service: Annotated[ArtifactService, Depends(get_artifact_service)],
    store: Annotated[PostgresStore, Depends(get_store)],
    user: Annotated[dict, Depends(get_current_user)],
) -> AgentHarness:
    return AgentHarness(
        settings,
        queue_service,
        run_service,
        artifact_service,
        store=store,
        event_writer=AgentEventWriter(settings, store, user["id"]),
    )


def get_pipeline_orchestrator(
    settings: Annotated[Settings, Depends(get_settings)],
    store: Annotated[PostgresStore, Depends(get_store)],
    user: Annotated[dict, Depends(get_current_user)],
) -> PipelineOrchestrator:
    with app.state.pipeline_orchestrators_lock:
        orchestrators: dict[str, PipelineOrchestrator] | None = getattr(
            app.state, "pipeline_orchestrators", None
        )
        if orchestrators is None:
            orchestrators = {}
            app.state.pipeline_orchestrators = orchestrators
        user_id = user["id"]
        orchestrator = orchestrators.get(user_id)
        if orchestrator is None:
            orchestrator = PipelineOrchestrator(settings, store, user_id=user_id)
            orchestrators[user_id] = orchestrator
        return orchestrator


def get_product_catalog(
    store: Annotated[PostgresStore, Depends(get_store)], user: Annotated[dict, Depends(get_current_user)],
) -> ProductCatalog:
    return ProductCatalog(store, user["id"])


def get_trend_radar_service(
    settings: Annotated[Settings, Depends(get_settings)],
    store: Annotated[PostgresStore, Depends(get_store)],
    user: Annotated[dict, Depends(get_current_user)],
) -> TrendRadarService:
    with app.state.trend_radar_services_lock:
        services: dict[str, TrendRadarService] | None = getattr(
            app.state, "trend_radar_services", None
        )
        if services is None:
            services = {}
            app.state.trend_radar_services = services
        user_id = user["id"]
        service = services.get(user_id)
        if service is None:
            service = TrendRadarService(settings, store, user_id)
            services[user_id] = service
        return service


@app.get("/api/v1/health", response_model=HealthResponse)
def health(_: Annotated[PostgresStore, Depends(get_store)]) -> HealthResponse:
    return HealthResponse(status="ok", version=app.version, time=datetime.now(timezone.utc))


def get_x_radar(
    settings: Annotated[Settings, Depends(get_settings)],
    store: Annotated[PostgresStore, Depends(get_store)],
) -> XRadar:
    return XRadar(settings, store)


@app.get("/api/v1/trend-radar/x", response_model=XRadarFeed)
def x_radar_feed(radar: Annotated[XRadar, Depends(get_x_radar)]) -> XRadarFeed:
    return radar.read_feed()


@app.post("/api/v1/trend-radar/x/refresh", response_model=XRadarFeed)
def refresh_x_radar(radar: Annotated[XRadar, Depends(get_x_radar)]) -> XRadarFeed:
    return radar.refresh()


@app.post("/api/v1/trend-radar/x/locations")
def x_radar_locations(radar: Annotated[XRadar, Depends(get_x_radar)]) -> dict:
    if not radar.settings.x_bearer_token:
        raise api_error(503, "X_RADAR_UNAVAILABLE", "Токен X API не настроен.")
    try:
        return radar.locations()
    except RadarBudgetExhausted as exc:
        raise api_error(429, "X_RADAR_BUDGET", "Дневной бюджет запросов X исчерпан.") from exc
    except X_ERRORS as exc:
        raise api_error(502, "X_RADAR_LOCATIONS", "Список локаций X временно недоступен.") from exc


def _x_webhook_secret_and_signature(request: Request, settings: Settings) -> tuple[str, str]:
    if not settings.x_radar_webhook_secret:
        raise api_error(404, "X_ACTIVITY_DISABLED", "X Activity webhook is disabled.")
    header = "X-Twitter-Webhooks-Signature" if settings.x_radar_webhook_oauth1 else "X-Twitter-Webhooks-Signature-OAuth2"
    signature = request.headers.get(header)
    if not signature:
        raise api_error(401, "X_ACTIVITY_SIGNATURE", "Missing X webhook signature.")
    return settings.x_radar_webhook_secret, signature


@app.get(X_ACTIVITY_PATH)
def x_radar_activity_crc(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    crc_token: Annotated[str, Query(max_length=48)],
    nonce: Annotated[str, Query(max_length=256)],
) -> dict[str, str]:
    secret, signature = _x_webhook_secret_and_signature(request, settings)
    token = crc_response(secret, crc_token, nonce, signature)
    if token is None:
        raise api_error(401, "X_ACTIVITY_CRC", "Invalid X webhook challenge.")
    return {"response_token": token}


@app.post(X_ACTIVITY_PATH)
async def receive_x_radar_activity(
    request: Request, radar: Annotated[XRadar, Depends(get_x_radar)],
) -> Response:
    secret, signature = _x_webhook_secret_and_signature(request, radar.settings)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_WEBHOOK_BYTES:
            raise api_error(413, "X_ACTIVITY_BODY", "X webhook payload is too large.")
        body.extend(chunk)
    raw = bytes(body)
    if not webhook_signature_valid(secret, raw, signature):
        raise api_error(401, "X_ACTIVITY_SIGNATURE", "Invalid X webhook signature.")
    try:
        event = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise api_error(400, "X_ACTIVITY_BODY", "Invalid X webhook payload.") from exc
    if not isinstance(event, dict):
        raise api_error(400, "X_ACTIVITY_BODY", "Invalid X webhook payload.")
    await asyncio.to_thread(store_activity, radar, event)
    return Response(status_code=200)


@app.get("/api/v1/trend-radar/latest", response_model=TrendReport | None)
def latest_trend_report(service: Annotated[TrendRadarService, Depends(get_trend_radar_service)]) -> TrendReport | None:
    return service.reports.latest()


@app.get("/api/v1/trend-radar", response_model=TrendReportListResponse)
def list_trend_reports(
    service: Annotated[TrendRadarService, Depends(get_trend_radar_service)],
    limit: Annotated[int, Query(ge=1, le=90)] = 30,
) -> TrendReportListResponse:
    items = service.reports.list(limit=limit)
    return TrendReportListResponse(items=items, total=len(items))


@app.post("/api/v1/trend-radar/run", response_model=TrendReport)
async def run_trend_radar_now(
    service: Annotated[TrendRadarService, Depends(get_trend_radar_service)],
    request: TrendRadarRunRequest | None = None,
) -> TrendReport:
    """Manually refresh today's research, optionally around an operator-supplied topic."""
    try:
        return await service.run_today(force=True, focus_query=request.query if request else "")
    except Exception as exc:
        raise api_error(
            503,
            "TREND_RADAR_UNAVAILABLE",
            "Радар трендов временно недоступен. Проверьте подключение к базе данных и перезапустите backend.",
        ) from exc


@app.post("/api/v1/auth/login", response_model=AuthSessionResponse)
def login(
    request: PasswordLoginRequest,
    settings: Annotated[Settings, Depends(get_settings)],
    auth: Annotated[DashboardAuth, Depends(get_dashboard_auth)],
) -> Response:
    if not settings.dashboard_password:
        raise api_error(503, "AUTH_NOT_CONFIGURED", "DASHBOARD_PASSWORD is not configured.")
    if not auth.password_matches(request.password, settings.dashboard_password):
        raise api_error(401, "INVALID_PASSWORD", "The password is incorrect.")
    response = JSONResponse(content=AuthSessionResponse(authenticated=False, passwordAccepted=True).model_dump())
    response.set_cookie(
        key=PASSWORD_GATE_COOKIE_NAME,
        value=auth.create_session(settings.auth_session_ttl_minutes),
        max_age=settings.auth_session_ttl_minutes * 60,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


@app.get("/api/v1/auth/x/login")
def login_with_x(
    request: Request,
    auth: Annotated[DashboardAuth, Depends(get_dashboard_auth)],
    oauth: Annotated[XOAuthService, Depends(get_oauth_service)],
) -> RedirectResponse:
    require_password_session(request, auth)
    try:
        return RedirectResponse(oauth.start_login(), status_code=302)
    except XOAuthConfigurationError as exc:
        raise api_error(503, "X_OAUTH_NOT_CONFIGURED", str(exc)) from exc


@app.get("/api/v1/auth/x/callback")
def x_oauth_callback(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    auth: Annotated[DashboardAuth, Depends(get_dashboard_auth)],
    oauth: Annotated[XOAuthService, Depends(get_oauth_service)],
    state: str | None = None,
    code: str | None = None,
    error: str | None = None,
) -> Response:
    if not has_password_session(request, auth):
        return RedirectResponse(
            url=oauth_error_redirect_url(settings.frontend_base_url, "Dashboard password session has expired."),
            status_code=302,
        )
    try:
        _, session_token = oauth.complete(state=state, code=code, error=error)
    except XOAuthError as exc:
        return RedirectResponse(
            url=oauth_error_redirect_url(settings.frontend_base_url, str(exc)),
            status_code=302,
        )
    response = RedirectResponse(url=frontend_redirect_url(settings.frontend_base_url, "oauth=connected"), status_code=302)
    if session_token:
        response.set_cookie(
            key=AUTH_COOKIE_NAME,
            value=session_token,
            max_age=settings.auth_session_ttl_minutes * 60,
            httponly=True,
            secure=settings.auth_cookie_secure,
            samesite="lax",
            path="/",
        )
    return response


@app.get("/api/v1/auth/session", response_model=AuthSessionResponse)
def auth_session(
    request: Request,
    auth: Annotated[DashboardAuth, Depends(get_dashboard_auth)],
    oauth: Annotated[XOAuthService, Depends(get_oauth_service)],
) -> AuthSessionResponse:
    if not has_password_session(request, auth):
        return AuthSessionResponse(authenticated=False, passwordAccepted=False)
    user = oauth.session_user(request.cookies.get(AUTH_COOKIE_NAME))
    return AuthSessionResponse(authenticated=bool(user), passwordAccepted=True, user=UserProfile(**user) if user else None)


@app.post("/api/v1/auth/logout", response_model=AuthSessionResponse)
def logout(
    request: Request,
    auth: Annotated[DashboardAuth, Depends(get_dashboard_auth)],
    oauth: Annotated[XOAuthService, Depends(get_oauth_service)],
) -> Response:
    require_password_session(request, auth)
    oauth.revoke_session(request.cookies.get(AUTH_COOKIE_NAME))
    auth.revoke_session(request.cookies.get(PASSWORD_GATE_COOKIE_NAME))
    response = JSONResponse(content=AuthSessionResponse(authenticated=False, passwordAccepted=False).model_dump())
    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
    response.delete_cookie(key=PASSWORD_GATE_COOKIE_NAME, path="/")
    return response


@app.get("/api/v1/x-accounts", response_model=list[XAccountResponse])
def list_x_accounts(
    oauth: Annotated[XOAuthService, Depends(get_oauth_service)], user: Annotated[dict, Depends(get_current_user)]
) -> list[XAccountResponse]:
    return [XAccountResponse(**account) for account in oauth.list_accounts(user["id"])]


@app.get("/api/v1/x-accounts/connect")
def connect_x_account(
    oauth: Annotated[XOAuthService, Depends(get_oauth_service)], user: Annotated[dict, Depends(get_current_user)]
) -> RedirectResponse:
    try:
        return RedirectResponse(oauth.start_connect(user["id"]), status_code=302)
    except XOAuthConfigurationError as exc:
        raise api_error(503, "X_OAUTH_NOT_CONFIGURED", str(exc)) from exc


@app.delete("/api/v1/x-accounts/{account_id}", status_code=204)
def disconnect_x_account(
    account_id: str,
    oauth: Annotated[XOAuthService, Depends(get_oauth_service)],
    user: Annotated[dict, Depends(get_current_user)],
) -> Response:
    try:
        oauth.disconnect(user["id"], account_id)
    except XOAuthError as exc:
        raise api_error(404, "X_ACCOUNT_NOT_FOUND", str(exc)) from exc
    return Response(status_code=204)


@app.get("/api/v1/settings")
def settings(
    settings_obj: Annotated[Settings, Depends(get_settings)],
    run_service: Annotated[RunService, Depends(get_run_service)],
):
    return get_public_settings(
        settings_obj,
        next_publish_allowed_at=run_service.next_publish_allowed_at(),
    )


@app.get("/api/v1/queue", response_model=QueueListResponse)
def list_queue(
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> QueueListResponse:
    items, total = queue_service.list_items(limit=limit, offset=offset)
    return QueueListResponse(items=items, total=total)


@app.get("/api/v1/queue/{item_id}", response_model=QueueItemDetail)
def get_queue_item(
    item_id: str,
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    run_service: Annotated[RunService, Depends(get_run_service)],
    quality_service: Annotated[QualityService, Depends(get_quality_service)],
) -> QueueItemDetail:
    item = queue_service.get_item(item_id)
    if item is None:
        raise api_error(404, "NOT_FOUND", "Queue item was not found.", {"itemId": item_id})
    runs = [run for run in run_service.list_runs(limit=200) if run.queueItemId == item_id]
    return QueueItemDetail(
        **item.model_dump(),
        validation=validate_post_text(item.text),
        quality=quality_service.evaluate(item, queue_service.list_items(limit=200)[0]),
        runs=runs,
    )


@app.post("/api/v1/queue/validate", response_model=ValidationResult)
def validate_queue_item(request: ValidatePostRequest) -> ValidationResult:
    return validate_post_text(request.text)


@app.post("/api/v1/queue", response_model=CreateQueueItemResponse)
def create_queue_item(
    request: CreateQueueItemRequest,
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    oauth: Annotated[XOAuthService, Depends(get_oauth_service)],
    user: Annotated[dict, Depends(get_current_user)],
) -> CreateQueueItemResponse:
    if request.xAccountId and not oauth.account_for_user(user["id"], request.xAccountId):
        raise api_error(404, "X_ACCOUNT_NOT_FOUND", "Selected X account was not found.")
    item = queue_service.create_item(
        request.text,
        source="api",
        scheduled_for=request.scheduledFor,
        pillar=request.pillar,
        cta_type=request.ctaType,
        target_url=request.targetUrl,
        utm_campaign=request.utmCampaign,
        utm_content=request.utmContent,
        notes=request.notes,
        x_account_id=request.xAccountId,
    )
    return CreateQueueItemResponse(id=item.id, status=item.status)


@app.patch("/api/v1/queue/{item_id}", response_model=QueueItemDetail)
def update_queue_item(
    item_id: str,
    request: UpdateQueueItemRequest,
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    run_service: Annotated[RunService, Depends(get_run_service)],
    quality_service: Annotated[QualityService, Depends(get_quality_service)],
    oauth: Annotated[XOAuthService, Depends(get_oauth_service)],
    user: Annotated[dict, Depends(get_current_user)],
) -> QueueItemDetail:
    if request.xAccountId and not oauth.account_for_user(user["id"], request.xAccountId):
        raise api_error(404, "X_ACCOUNT_NOT_FOUND", "Selected X account was not found.")
    aliases = {
        "ctaType": "cta_type", "targetUrl": "target_url", "utmCampaign": "utm_campaign",
        "utmContent": "utm_content", "scheduledFor": "scheduled_for", "xAccountId": "x_account_id",
    }
    changes = {aliases.get(name, name): value for name, value in request.model_dump(exclude_unset=True).items()}
    item = queue_service.update_item(item_id, **changes)
    if item is None:
        raise api_error(404, "NOT_FOUND", "Queue item was not found.", {"itemId": item_id})
    runs = [run for run in run_service.list_runs(limit=200) if run.queueItemId == item_id]
    return QueueItemDetail(
        **item.model_dump(),
        validation=validate_post_text(item.text),
        quality=quality_service.evaluate(item, queue_service.list_items(limit=200)[0]),
        runs=runs,
    )


@app.post("/api/v1/queue/{item_id}/approve", response_model=QueueItemDetail)
def approve_queue_item(
    item_id: str,
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    run_service: Annotated[RunService, Depends(get_run_service)],
    quality_service: Annotated[QualityService, Depends(get_quality_service)],
) -> QueueItemDetail:
    try:
        item = queue_service.approve_item(item_id)
    except ValueError as exc:
        raise api_error(409, "APPROVAL_BLOCKED", str(exc), {"itemId": item_id}) from exc
    if item is None:
        raise api_error(404, "NOT_FOUND", "Queue item was not found.", {"itemId": item_id})
    runs = [run for run in run_service.list_runs(limit=200) if run.queueItemId == item_id]
    return QueueItemDetail(
        **item.model_dump(),
        validation=validate_post_text(item.text),
        quality=quality_service.evaluate(item, queue_service.list_items(limit=200)[0]),
        runs=runs,
    )


@app.post("/api/v1/queue/{item_id}/skip", response_model=QueueItemDetail)
def skip_queue_item(
    item_id: str,
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    run_service: Annotated[RunService, Depends(get_run_service)],
    quality_service: Annotated[QualityService, Depends(get_quality_service)],
) -> QueueItemDetail:
    item = queue_service.skip_item(item_id)
    if item is None:
        raise api_error(404, "NOT_FOUND", "Queue item was not found.", {"itemId": item_id})
    runs = [run for run in run_service.list_runs(limit=200) if run.queueItemId == item_id]
    return QueueItemDetail(
        **item.model_dump(),
        validation=validate_post_text(item.text),
        quality=quality_service.evaluate(item, queue_service.list_items(limit=200)[0]),
        runs=runs,
    )


@app.post("/api/v1/queue/{item_id}/reject", response_model=QueueItemDetail)
def reject_queue_item(
    item_id: str,
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    run_service: Annotated[RunService, Depends(get_run_service)],
    quality_service: Annotated[QualityService, Depends(get_quality_service)],
) -> QueueItemDetail:
    item = queue_service.reject_item(item_id)
    if item is None:
        raise api_error(404, "NOT_FOUND", "Queue item was not found.", {"itemId": item_id})
    runs = [run for run in run_service.list_runs(limit=200) if run.queueItemId == item_id]
    return QueueItemDetail(
        **item.model_dump(),
        validation=validate_post_text(item.text),
        quality=quality_service.evaluate(item, queue_service.list_items(limit=200)[0]),
        runs=runs,
    )


@app.get("/api/v1/runs", response_model=RunListResponse)
def list_runs(
    run_service: Annotated[RunService, Depends(get_run_service)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> RunListResponse:
    items = run_service.list_runs(limit=limit)
    return RunListResponse(items=items, total=len(items))


@app.get("/api/v1/runs/{run_id}", response_model=RunDetail)
def get_run(run_id: str, run_service: Annotated[RunService, Depends(get_run_service)]) -> RunDetail:
    run = run_service.get_run(run_id)
    if run is None:
        raise api_error(404, "NOT_FOUND", "Run was not found.", {"runId": run_id})
    return run


def _owned_queue_item_or_404(queue_service: QueueService, item_id: str) -> QueueItem:
    item = queue_service.get_item(item_id)
    if item is None:
        raise api_error(404, "NOT_FOUND", "Queue item was not found.", {"itemId": item_id})
    return item


@app.post("/api/v1/queue/{item_id}/reconcile-publish")
def reconcile_queue_publish(
    item_id: str,
    request: ReconcilePublishRequest,
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    funnel: Annotated[FunnelService, Depends(get_funnel_service)],
) -> QueueItem:
    item = queue_service.reconcile_publish(item_id, posted=request.outcome == "posted")
    if item is None:
        raise api_error(404, "NOT_FOUND", "Queue item was not found.", {"itemId": item_id})
    funnel.log_event(item, status=f"publish_reconciled_{request.outcome}")
    return item


@app.post("/api/v1/runs/dry-run", response_model=StartRunResponse)
def start_dry_run(
    request: StartRunRequest,
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    run_service: Annotated[RunService, Depends(get_run_service)],
):
    _owned_queue_item_or_404(queue_service, request.queueItemId)
    run = run_service.start_dry_run(request.queueItemId)
    return StartRunResponse(runId=run.id, status=run.status)


@app.post("/api/v1/runs/publish", response_model=StartRunResponse)
async def start_publish(
    request: StartPublishRequest,
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    run_service: Annotated[RunService, Depends(get_run_service)],
):
    _owned_queue_item_or_404(queue_service, request.queueItemId)
    if not request.confirm:
        raise api_error(400, "VALIDATION_ERROR", "Publish confirmation is required.", {"field": "confirm"})
    allowed, reason = run_service.can_start_publish(request.queueItemId)
    if not allowed:
        raise api_error(409, "POSTING_DISABLED", reason or "Publishing is disabled.")
    run = run_service.start_publish(request.queueItemId, expected_updated_at=request.expectedUpdatedAt)
    if run.status == "blocked":
        raise api_error(409, "PUBLISH_BLOCKED", run.message or "Publishing is unavailable.")
    return StartRunResponse(runId=run.id, status=run.status)


@app.get("/api/v1/artifacts", response_model=ArtifactListResponse)
def list_artifacts(
    artifact_service: Annotated[ArtifactService, Depends(get_artifact_service)],
    type: ArtifactType | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ArtifactListResponse:
    return ArtifactListResponse(items=artifact_service.list_artifacts(artifact_type=type, limit=limit))


@app.get("/api/v1/artifacts/{artifact_id}/download")
def download_artifact(artifact_id: str, artifact_service: Annotated[ArtifactService, Depends(get_artifact_service)]):
    path = artifact_service.resolve_artifact_path(artifact_id)
    if path is None:
        raise api_error(404, "ARTIFACT_NOT_ALLOWED", "Artifact was not found or is not allowed.")
    return FileResponse(path)


@app.get("/api/v1/funnel/export.csv")
def export_funnel_csv(funnel_service: Annotated[FunnelService, Depends(get_funnel_service)]):
    return Response(
        content=funnel_service.export_csv(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="funnel-export.csv"'},
    )


@app.get("/api/v1/agent/capabilities", response_model=AgentCapabilities)
def agent_capabilities(harness: Annotated[AgentHarness, Depends(get_agent_harness)]) -> AgentCapabilities:
    return harness.get_capabilities()


@app.post("/api/v1/agent/proposals", response_model=DraftProposal)
def agent_propose_post(
    request: AgentProposalRequest,
    harness: Annotated[AgentHarness, Depends(get_agent_harness)],
) -> DraftProposal:
    return harness.propose_post(request)


@app.post("/api/v1/agent/drafts", response_model=AgentDraftResponse)
def agent_create_draft(
    request: CreateAgentDraftRequest,
    harness: Annotated[AgentHarness, Depends(get_agent_harness)],
) -> AgentDraftResponse:
    try:
        return harness.create_draft(request)
    except ValueError as exc:
        raise api_error(400, "POLICY_BLOCKED", str(exc)) from exc


@app.post("/api/v1/agent/runs/dry-run", response_model=StartRunResponse)
def agent_start_dry_run(
    request: StartRunRequest,
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    harness: Annotated[AgentHarness, Depends(get_agent_harness)],
) -> StartRunResponse:
    _owned_queue_item_or_404(queue_service, request.queueItemId)
    try:
        run = harness.start_dry_run(request.queueItemId)
    except ValueError as exc:
        raise api_error(400, "POLICY_BLOCKED", str(exc)) from exc
    return StartRunResponse(runId=run.id, status=run.status)


@app.post("/api/v1/agent/runs/publish-request", response_model=AgentPublishDecision)
def agent_request_publish(
    request: AgentPublishRequest,
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    harness: Annotated[AgentHarness, Depends(get_agent_harness)],
) -> AgentPublishDecision:
    _owned_queue_item_or_404(queue_service, request.queueItemId)
    return harness.request_publish(request)


@app.post("/api/v1/conversations", response_model=CreateConversationResponse)
def create_conversation(
    request: CreateConversationRequest,
    orchestrator: Annotated[PipelineOrchestrator, Depends(get_pipeline_orchestrator)],
) -> CreateConversationResponse:
    conversation = orchestrator.create_conversation(request.title)
    return CreateConversationResponse(id=conversation.id, sessionNumber=conversation.sessionNumber)


@app.get("/api/v1/pipeline-agents", response_model=list[PipelineAgentConfig])
def list_pipeline_agents(
    orchestrator: Annotated[PipelineOrchestrator, Depends(get_pipeline_orchestrator)],
) -> list[PipelineAgentConfig]:
    return orchestrator.list_agent_configs()


@app.get("/api/v1/products", response_model=list[CatalogProduct])
def list_products(catalog: Annotated[ProductCatalog, Depends(get_product_catalog)]) -> list[CatalogProduct]:
    return catalog.list()


@app.post("/api/v1/products", response_model=CatalogProduct, status_code=201)
def create_product(brief: ProductBrief, catalog: Annotated[ProductCatalog, Depends(get_product_catalog)]) -> CatalogProduct:
    return catalog.create(brief)


@app.get("/api/v1/products/{product_id}", response_model=CatalogProduct)
def get_product(product_id: str, catalog: Annotated[ProductCatalog, Depends(get_product_catalog)]) -> CatalogProduct:
    try:
        return catalog.get(product_id)
    except ProductNotFound as exc:
        raise api_error(404, "NOT_FOUND", str(exc), {"productId": product_id}) from exc


@app.put("/api/v1/products/{product_id}", response_model=CatalogProduct)
def update_product(
    product_id: str, brief: ProductBrief, catalog: Annotated[ProductCatalog, Depends(get_product_catalog)],
) -> CatalogProduct:
    try:
        return catalog.update(product_id, brief)
    except ProductNotFound as exc:
        raise api_error(404, "NOT_FOUND", str(exc), {"productId": product_id}) from exc


@app.put("/api/v1/pipeline-agents/{agent_id}", response_model=PipelineAgentConfig)
def update_pipeline_agent(
    agent_id: str,
    request: UpdatePipelineAgentRequest,
    orchestrator: Annotated[PipelineOrchestrator, Depends(get_pipeline_orchestrator)],
) -> PipelineAgentConfig:
    try:
        return orchestrator.update_agent_config(agent_id, request)
    except ValueError as exc:
        raise api_error(404, "NOT_FOUND", str(exc), {"agentId": agent_id}) from exc


@app.get("/api/v1/conversations", response_model=ConversationListResponse)
def list_conversations(
    orchestrator: Annotated[PipelineOrchestrator, Depends(get_pipeline_orchestrator)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ConversationListResponse:
    items, total = orchestrator.list_conversations(limit=limit, offset=offset)
    return ConversationListResponse(items=items, total=total)


@app.get("/api/v1/conversations/sessions/{session_number}", response_model=ConversationDetail)
def get_conversation_by_number(
    session_number: int,
    orchestrator: Annotated[PipelineOrchestrator, Depends(get_pipeline_orchestrator)],
) -> ConversationDetail:
    conversation = orchestrator.get_conversation_by_number(session_number)
    if conversation is None:
        raise api_error(404, "NOT_FOUND", "Session was not found.", {"sessionNumber": session_number})
    return conversation


@app.get("/api/v1/conversations/{conversation_id}", response_model=ConversationDetail)
def get_conversation(
    conversation_id: str,
    orchestrator: Annotated[PipelineOrchestrator, Depends(get_pipeline_orchestrator)],
) -> ConversationDetail:
    conversation = orchestrator.get_conversation(conversation_id)
    if conversation is None:
        raise api_error(404, "NOT_FOUND", "Conversation was not found.", {"conversationId": conversation_id})
    return conversation


@app.delete("/api/v1/conversations/{conversation_id}", status_code=204, response_class=Response)
def delete_conversation(
    conversation_id: str,
    orchestrator: Annotated[PipelineOrchestrator, Depends(get_pipeline_orchestrator)],
) -> Response:
    if not orchestrator.delete_conversation(conversation_id):
        raise api_error(404, "NOT_FOUND", "Conversation was not found.", {"conversationId": conversation_id})
    return Response(status_code=204)


@app.post("/api/v1/conversations/{conversation_id}/messages", response_model=StartPipelineResponse)
async def create_chat_message(
    conversation_id: str,
    request: CreateChatMessageRequest,
    orchestrator: Annotated[PipelineOrchestrator, Depends(get_pipeline_orchestrator)],
) -> StartPipelineResponse:
    try:
        message, run = orchestrator.start(
            conversation_id, request.content, custom_prompt=request.customPrompt, product_id=request.productId,
        )
    except ProductNotFound as exc:
        raise api_error(404, "NOT_FOUND", str(exc), {"productId": request.productId}) from exc
    except ValueError as exc:
        raise api_error(404, "NOT_FOUND", str(exc), {"conversationId": conversation_id}) from exc
    return StartPipelineResponse(messageId=message.id, pipelineRunId=run.id)


@app.get("/api/v1/pipeline-runs/{run_id}", response_model=PipelineRun)
def get_pipeline_run(
    run_id: str,
    orchestrator: Annotated[PipelineOrchestrator, Depends(get_pipeline_orchestrator)],
) -> PipelineRun:
    run = orchestrator.get_run(run_id)
    if run is None:
        raise api_error(404, "NOT_FOUND", "Pipeline run was not found.", {"pipelineRunId": run_id})
    return run


@app.get("/api/v1/pipeline-runs/{run_id}/events")
async def stream_pipeline_run(
    run_id: str,
    orchestrator: Annotated[PipelineOrchestrator, Depends(get_pipeline_orchestrator)],
):
    if orchestrator.get_run(run_id) is None:
        raise api_error(404, "NOT_FOUND", "Pipeline run was not found.", {"pipelineRunId": run_id})
    return StreamingResponse(
        orchestrator.stream(run_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/v1/pipeline-runs/{run_id}/retry", response_model=PipelineRun)
async def retry_pipeline_run(
    run_id: str,
    orchestrator: Annotated[PipelineOrchestrator, Depends(get_pipeline_orchestrator)],
) -> PipelineRun:
    if orchestrator.get_run(run_id) is None:
        raise api_error(404, "NOT_FOUND", "Pipeline run was not found.", {"pipelineRunId": run_id})
    try:
        return orchestrator.retry(run_id)
    except ValueError as exc:
        raise api_error(409, "RETRY_BLOCKED", str(exc), {"pipelineRunId": run_id}) from exc


@app.post("/api/v1/pipeline-runs/{run_id}/create-draft", response_model=CreatePipelineDraftResponse)
def create_pipeline_draft(
    run_id: str,
    request: CreatePipelineDraftRequest,
    orchestrator: Annotated[PipelineOrchestrator, Depends(get_pipeline_orchestrator)],
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
) -> CreatePipelineDraftResponse:
    if orchestrator.get_run(run_id) is None:
        raise api_error(404, "NOT_FOUND", "Pipeline run was not found.", {"pipelineRunId": run_id})
    try:
        item = orchestrator.create_draft(
            run_id,
            request.candidateId,
            queue_service=queue_service,
            pillar=request.pillar,
            cta_type=request.ctaType,
            target_url=request.targetUrl,
            utm_campaign=request.utmCampaign,
            utm_content=request.utmContent,
        )
    except ValueError as exc:
        raise api_error(409, "DRAFT_BLOCKED", str(exc), {"pipelineRunId": run_id}) from exc
    return CreatePipelineDraftResponse(id=item.id, status=item.status)
