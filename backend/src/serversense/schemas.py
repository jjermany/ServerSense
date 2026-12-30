from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field


class SetupRequest(BaseModel):
    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=12, max_length=256)
    server_name: str = Field(default="My Server", min_length=1, max_length=120)
    demo_mode: bool = False


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)
    code: str | None = Field(default=None, min_length=1, max_length=64)


class MFARequiredResponse(BaseModel):
    mfa_required: bool = True


class MFAPasswordRequest(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class MFAVerifyRequest(MFAPasswordRequest):
    code: str = Field(min_length=1, max_length=64)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    is_admin: bool


class StoragePoint(BaseModel):
    timestamp: datetime
    total_bytes: int
    used_bytes: int
    free_bytes: int
    projected: bool = False


class ForecastWindow(BaseModel):
    window_days: int
    bytes_per_day: float | None
    days_remaining: float | None
    exhaustion_date: datetime | None
    confidence: str
    sample_count: int


class ForecastResponse(BaseModel):
    sampled_at: datetime
    scope: str
    current_total_bytes: int
    current_used_bytes: int
    current_free_bytes: int
    forecasts: list[ForecastWindow]
    recommended_window_days: int | None


_PROVIDER_PATTERN = "^(disabled|ollama|openai_compatible|codex)$"
_REASONING_PATTERN = "^(default|off|on|low|medium|high)$"


class AISettings(BaseModel):
    """User-facing SENSE choices. ServerSense manages every other tuning bound.

    Unknown fields, including tuning values sent by older clients, are ignored.
    """

    model_config = ConfigDict(extra="ignore")

    provider: str = Field(default="disabled", pattern=_PROVIDER_PATTERN)
    model: str = Field(default="", max_length=200)
    endpoint: str = Field(default="", max_length=2000)
    api_key: str | None = Field(default=None, max_length=500)
    reasoning_effort: str = Field(default="default", pattern=_REASONING_PATTERN)
    fallback_provider: str = Field(default="disabled", pattern=_PROVIDER_PATTERN)
    fallback_model: str = Field(default="", max_length=200)
    fallback_endpoint: str = Field(default="", max_length=2000)
    fallback_api_key: str | None = Field(default=None, max_length=500)
    fallback_reasoning_effort: str = Field(default="default", pattern=_REASONING_PATTERN)
    conversation_retention_days: int = Field(default=30, ge=1, le=365)
    response_timeout_seconds: int = Field(default=300, ge=30, le=3600)
    notify_long_running_jobs: bool = True
    browser_notifications: bool = False
    proactive_insights: bool = False
    dashboard_summaries: bool = False


class GeneralSettingsUpdate(BaseModel):
    timezone: str = Field(min_length=1, max_length=100)


class AlertSettings(BaseModel):
    free_percent_threshold: float = Field(default=10, ge=1, le=50)
    forecast_days_threshold: int = Field(default=90, ge=1, le=3650)
    temperature_c_threshold: float = Field(default=50, ge=30, le=90)
    notify_storage_low: bool = True
    notify_forecast_low: bool = True
    notify_disk_smart: bool = True
    notify_disk_temperature: bool = True
    notify_container_stopped: bool = True
    notify_sense_jobs: bool = True
    notify_ai_errors: bool = True
    webhook_enabled: bool = False
    webhook_url: str | None = Field(default=None, max_length=2000)
    discord_enabled: bool = False
    discord_webhook_url: str | None = Field(default=None, max_length=2000)
    pushover_enabled: bool = False
    pushover_user_key: str | None = Field(default=None, max_length=200)
    pushover_app_token: str | None = Field(default=None, max_length=200)
    email_enabled: bool = False
    smtp_host: str = Field(default="", max_length=253)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_security: str = Field(default="starttls", pattern="^(starttls|tls|none)$")
    smtp_username: str | None = Field(default=None, max_length=500)
    smtp_password: str | None = Field(default=None, max_length=500)
    email_from: str = Field(default="", max_length=320)
    email_to: str = Field(default="", max_length=320)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    conversation_id: int | None = None


class ChatResponse(BaseModel):
    conversation_id: int
    message: str
    tools_used: list[str]
    model: str
    source: str = "serversense"
    job_id: str | None = None


class ConversationRename(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class JobViewerPresence(BaseModel):
    viewer_id: str = Field(min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$")
    visible: bool


class JobNotificationPreference(BaseModel):
    notify_on_completion: bool


class MediaLibraryRoot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=32)
    name: str = Field(min_length=1, max_length=80)
    path: str = Field(min_length=1, max_length=240)
    kind: str = Field(pattern="^(movie|tv|music)$")


class MediaLibrarySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    roots: list[MediaLibraryRoot] = Field(default_factory=list, max_length=8)


class ShareUsageSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    path: str = Field(default="", max_length=240)
    interval: str = Field(default="weekly", pattern="^(manual|daily|weekly)$")
    excluded_shares: list[str] = Field(default_factory=list, max_length=50)
    # Left out, the saved choice stays.
    file_access: str | None = Field(default=None, pattern="^(read_only|allow_delete)$")


class MediaIntegrationRequest(BaseModel):
    provider: str = Field(pattern="^(sonarr|radarr|qbittorrent|plex)$")
    name: str = Field(min_length=1, max_length=160)
    url: str = Field(min_length=1, max_length=2000)
    # A Sonarr/Radarr API key, a Plex token, or the qBittorrent password.
    api_key: str | None = Field(default=None, max_length=500)
    username: str | None = Field(default=None, max_length=160)
    min_seed_days: int | None = Field(default=None, ge=0, le=3650)
    enabled: bool = True


class DownloadCommandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[Annotated[str, Field(pattern="^[0-9a-f]{20}$")]] = Field(
        min_length=1, max_length=3000
    )


class DownloadDeleteRequest(DownloadCommandRequest):
    confirmation: str = Field(max_length=20)


class DashboardResponse(BaseModel):
    updated_at: datetime | None
    timezone: str
    server: dict[str, Any]
    storage: dict[str, Any]
    system: dict[str, Any]
    disks: list[dict[str, Any]]
    containers: list[dict[str, Any]]
    alerts: list[dict[str, Any]]
    insights: list[dict[str, Any]]
    summary_status: dict[str, Any]
    demo_mode: bool
