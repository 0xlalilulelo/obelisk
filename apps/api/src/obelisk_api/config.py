"""Application settings, loaded from the environment (pydantic-settings).

One source of truth for config. Secrets come from .env locally and Doppler in
shared envs; nothing is hardcoded.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# The repo-root .env is the single source of truth (matches the README). Resolved
# absolutely so it loads regardless of CWD; pydantic ignores it if absent (e.g. in
# Docker, where env vars are injected directly).
_ROOT_ENV = Path(__file__).resolve().parents[4] / ".env"


class Settings(BaseSettings):
    """Secrets are declared with ``repr=False``: settings objects end up in tracebacks,
    logs and error reports, and must never print a credential."""

    model_config = SettingsConfigDict(
        env_file=(str(_ROOT_ENV), ".env"), extra="ignore", case_sensitive=False
    )

    # --- LLM ---
    anthropic_api_key: str = Field(default="", repr=False)
    obelisk_model: str = "claude-sonnet-4-6"
    # Hard USD ceiling for a single coach reply (one request to the agent loop).
    max_cost_usd: float = 1.50
    # Spend limits (USD; 0 turns a limit off). The host pays for every reply, so each
    # athlete has a daily and a monthly ceiling, and the whole service a daily one.
    # Days and months are UTC calendar periods.
    user_daily_cost_cap_usd: float = 2.00
    user_monthly_cost_cap_usd: float = 15.00
    service_daily_cost_cap_usd: float = 25.00

    # --- Database ---
    database_url: str = Field(
        default="postgresql+psycopg://obelisk:obelisk@localhost:5432/obelisk", repr=False
    )

    # --- Auth: Clerk ---
    clerk_issuer: str = ""
    clerk_audience: str | None = None
    clerk_secret_key: str = Field(default="", repr=False)
    # Dev-only auth escape hatch: when set (and environment != "production") a
    # request bearing exactly this token authenticates as a synthetic dev user.
    # Lets the iOS simulator / E2E hit a local backend without a live Clerk.
    dev_auth_token: str = Field(default="", repr=False)
    dev_auth_sub: str = "dev_user"

    # --- Object storage ---
    obelisk_s3_bucket: str = "obelisk-artifacts"
    obelisk_s3_region: str = "auto"
    obelisk_s3_endpoint: str | None = None

    # --- Observability ---
    sentry_dsn: str = Field(default="", repr=False)
    environment: str = "development"
    log_level: str = "INFO"

    # --- Rate limiting (slowapi; PRD security checklist) ---
    rate_limit_enabled: bool = True

    # --- Subscriptions (PRD §2.6; all optional — features gate on presence) ---
    stripe_secret_key: str = Field(default="", repr=False)
    stripe_webhook_secret: str = Field(default="", repr=False)
    stripe_price_monthly: str = ""
    stripe_price_annual: str = ""
    stripe_success_url: str = "https://app.obelisk.fit/settings?checkout=success"
    stripe_cancel_url: str = "https://app.obelisk.fit/settings?checkout=cancel"
    # Apple: when verification is off (no key) the StoreKit JWS is decoded but its
    # signature chain is NOT checked — dev/test only, never production.
    apple_bundle_id: str = "fit.obelisk.ios"
    apple_storekit_verification: bool = False

    # --- Push (APNs via aioapns; PRD §2.3) ---
    apns_key_id: str = ""
    apns_team_id: str = ""
    apns_private_key: str = Field(default="", repr=False)  # the .p8 contents
    apns_topic: str = "fit.obelisk.ios"
    apns_use_sandbox: bool = True
    push_scheduler_enabled: bool = False

    # --- Product analytics (PostHog; PRD §2.8) ---
    posthog_api_key: str = Field(default="", repr=False)
    posthog_host: str = "https://us.i.posthog.com"

    # --- CORS (desktop dev server + Tauri origin) ---
    cors_origins: list[str] = [
        "http://localhost:1420",
        "http://localhost:5173",
        "tauri://localhost",
        "https://tauri.localhost",
    ]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
