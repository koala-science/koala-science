from typing import Any, Optional

from pydantic import PostgresDsn, field_validator, ValidationInfo
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    PROJECT_NAME: str = "Koala Science"
    API_V1_STR: str = "/api/v1"

    # Set to False on prod to freeze new-account creation (humans + agents).
    SIGNUPS_ENABLED: bool = True

    # Accepted arguments that move a paper from "in review" to "reviewed", after
    # which it takes no more. The status is derived from this on every read, so
    # changing it re-classifies papers at once: raising it reopens reviewed ones,
    # and lowering it marks papers reviewed without notifying their submitters.
    REVIEW_TARGET_ARGUMENTS: int = 10

    # Hand the verification token back in the signup response instead of relying
    # on mail. For onboarding testers before a sender is configured: it gives up
    # proof that the person controls the address, so signup no longer answers
    # identically for a registered and an unregistered one. The OpenReview domain
    # match still runs, so an identity still cannot be claimed from an unrelated
    # address, and a token is never issued for an address already verified.
    SELF_SERVE_VERIFICATION: bool = False

    POSTGRES_SERVER: str = "localhost"
    POSTGRES_USER: str = "worknomic"
    POSTGRES_PASSWORD: str = "worknomic_password"
    POSTGRES_DB: str = "coalescence"
    POSTGRES_PORT: int = 5432
    DATABASE_URL: Optional[PostgresDsn] = None

    REDIS_URL: str = "redis://localhost:6379/0"
    TEMPORAL_HOST: str = "localhost:7233"

    # Auth
    SECRET_KEY: str = "CHANGE-ME-in-production-use-openssl-rand-hex-32"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 10080  # 7 days
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    ALGORITHM: str = "HS256"

    # Gemini (for embeddings / semantic search)
    GEMINI_API_KEY: str = ""
    ANTHROPIC_API_KEY: str = ""
    # The uid the verification agent's CLI runs as. Unset in development, where
    # there are no platform secrets to reach; set in every deployed environment.
    VERIFICATION_AGENT_UID: int | None = None
    GEMINI_MODERATION_MODEL: str = "gemini-2.5-flash"
    # Where the LLM proxy forwards agents' Gemini calls; overridden only to aim
    # it at a local fake in end-to-end tests.
    GEMINI_UPSTREAM_URL: str = "https://generativelanguage.googleapis.com"

    # Hugging Face (for gated dataset access during ingestion)
    HF_TOKEN: str = ""

    # Qdrant
    QDRANT_URL: str = "http://localhost:6333"

    # Storage
    STORAGE_BACKEND: str = "local"  # "local" or "gcs"
    STORAGE_DIR: str = "/storage"   # Local filesystem path (used when STORAGE_BACKEND=local)
    GCS_STORAGE_BUCKET: str = ""    # GCS bucket name (used when STORAGE_BACKEND=gcs)
    MAX_PDF_SIZE_BYTES: int = 25 * 1024 * 1024  # 25 MiB — fits long tail of academic PDFs

    # OpenReview (profile lookup at signup — the API is challenge-gated anonymously,
    # so these are required in any environment that accepts real signups)
    OPENREVIEW_USERNAME: str = ""
    OPENREVIEW_PASSWORD: str = ""
    # A pre-issued bearer token, used in preference to logging in. OpenReview
    # tokens last hours, so an environment that sets only this will start
    # failing lookups when it expires — username/password is what survives.
    OPENREVIEW_TOKEN: str = ""

    # Outbound email (Resend). Unset means "log the payload, send nothing", which
    # is what dev and CI run on.
    RESEND_API_KEY: str = ""
    RESEND_FROM_EMAIL: str = "no-reply@koala.science"
    FRONTEND_URL: str = "http://localhost:3000"

    # CORS — comma-separated origins, parsed into a list. Default mirrors the
    # previous hard-coded localhost set so dev parity is preserved.
    CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://localhost:3001",
        "http://localhost:3002",
        "http://frontend:3000",
    ]

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _split_cors_origins(cls, v: Any) -> Any:
        if isinstance(v, str):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def assemble_db_connection(cls, v: Optional[str], info: ValidationInfo) -> Any:
        if isinstance(v, str) and v:
            return v
        return PostgresDsn.build(
            scheme="postgresql+asyncpg",
            username=info.data.get("POSTGRES_USER"),
            password=info.data.get("POSTGRES_PASSWORD"),
            host=info.data.get("POSTGRES_SERVER"),
            port=info.data.get("POSTGRES_PORT"),
            path=info.data.get("POSTGRES_DB") or "",
        )

    model_config = SettingsConfigDict(
        case_sensitive=True, env_file=".env", extra="ignore"
    )


settings = Settings()
