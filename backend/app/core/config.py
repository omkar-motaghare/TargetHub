from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_ENVIRONMENTS = {"dev", "development", "test"}
MIN_SECRET_KEY_LENGTH = 32
PLACEHOLDER_SECRET_KEYS = {
    "replace-me",
    "please-change-this",
    "changeme",
    "targethub-dev-only-change-me",
}


class Settings(BaseSettings):
    """
    TargetHub application configuration.
    Values are loaded from the .env file.
    """

    app_name: str = "TargetHub"
    app_version: str = "0.2.0"
    environment: str = "production"

    host: str = "0.0.0.0"
    port: int = 8000
    api_workers: int | None = None

    log_level: str = "INFO"

    database_url: str = "sqlite:///targethub.db"

    secret_key: str
    targethub_public_url: str = "http://localhost:5051"

    # One-time first-admin bootstrap. Unset/empty disables bootstrap entirely.
    admin_bootstrap_token: str | None = None

    # Bearer token for Prometheus scrapes of /metrics. Admin JWTs are also accepted.
    metrics_token: str | None = None

    # Access tokens are short-lived; the UI renews them with a rotating refresh token.
    access_token_minutes: int = 15
    # PBKDF2-SHA256 work factor for new hashes; older hashes are upgraded at login.
    password_hash_iterations: int = 600_000
    refresh_token_hours: int = 168

    # Simulated providers (fake power/serial/etc.). Unset: allowed only in development/test.
    allow_simulated_providers: bool | None = None

    @property
    def simulation_enabled(self) -> bool:
        if self.allow_simulated_providers is not None:
            return self.allow_simulated_providers
        return self.environment.lower() in DEV_ENVIRONMENTS

    # Uploaded firmware artifacts: stored on local disk, handed to agents through short-lived signed links.
    artifact_dir: str = "artifacts"
    artifact_max_bytes: int = 512 * 1024 * 1024
    artifact_url_ttl_seconds: int = 900
    # "local" keeps files on disk (ARTIFACT_DIR); "s3" stores new uploads in an S3-compatible bucket
    # (AWS S3, MinIO, Ceph...). Existing artifacts stay where they were written.
    artifact_storage: str = "local"
    artifact_s3_bucket: str = ""
    artifact_s3_prefix: str = "artifacts/"
    artifact_s3_endpoint_url: str = ""
    artifact_s3_region: str = ""

    # Shared Hub spool for reservation-bound browser file transfers.
    file_transfer_dir: str = "file_transfers"
    file_transfer_shared: bool = False
    file_transfer_global_max_bytes: int = 20 * 1024 * 1024 * 1024
    file_transfer_global_max_active: int = 100
    file_transfer_user_max_bytes: int = 2 * 1024 * 1024 * 1024
    file_transfer_user_max_active: int = 4
    file_transfer_agent_max_bytes: int = 4 * 1024 * 1024 * 1024
    file_transfer_agent_max_active: int = 8
    file_transfer_max_file_bytes: int = 512 * 1024 * 1024
    file_transfer_ttl_seconds: int = 3600
    file_transfer_callback_ttl_seconds: int = 900
    file_transfer_io_timeout_seconds: float = 60.0
    file_transfer_connect_timeout_seconds: float = 10.0
    file_transfer_max_entries: int = 1000
    file_transfer_chunk_bytes: int = 1024 * 1024

    # Background lab maintenance (expiry, warnings, waitlist, retention).
    scheduler_enabled: bool = True
    scheduler_interval_seconds: int = 30

    # Failed logins / password changes allowed per client IP + username within the window.
    auth_max_failures: int = 5
    auth_failure_window_seconds: int = 300
    registration_max_attempts: int = 10
    registration_window_seconds: int = 300

    @model_validator(mode="after")
    def check_artifact_storage(self) -> "Settings":
        if self.artifact_storage not in {"local", "s3"}:
            raise ValueError("ARTIFACT_STORAGE must be 'local' or 's3'")
        if self.artifact_storage == "s3" and not self.artifact_s3_bucket.strip():
            raise ValueError("ARTIFACT_S3_BUCKET is required when ARTIFACT_STORAGE=s3")
        return self

    @model_validator(mode="after")
    def reject_weak_secret_key(self) -> "Settings":
        if self.environment.lower() in DEV_ENVIRONMENTS:
            return self
        key = self.secret_key.strip()
        if len(key) < MIN_SECRET_KEY_LENGTH or key.lower() in PLACEHOLDER_SECRET_KEYS:
            raise ValueError(
                f"SECRET_KEY must be a random value of at least {MIN_SECRET_KEY_LENGTH} "
                "characters unless ENVIRONMENT=development"
            )
        return self

    @model_validator(mode="after")
    def check_file_transfer_limits(self) -> "Settings":
        positive = (
            self.file_transfer_global_max_bytes,
            self.file_transfer_global_max_active,
            self.file_transfer_user_max_bytes,
            self.file_transfer_user_max_active,
            self.file_transfer_agent_max_bytes,
            self.file_transfer_agent_max_active,
            self.file_transfer_max_file_bytes,
            self.file_transfer_ttl_seconds,
            self.file_transfer_callback_ttl_seconds,
            self.file_transfer_io_timeout_seconds,
            self.file_transfer_connect_timeout_seconds,
            self.file_transfer_max_entries,
            self.file_transfer_chunk_bytes,
        )
        if any(value <= 0 for value in positive):
            raise ValueError("FILE_TRANSFER_* limits must be positive")
        if self.file_transfer_max_file_bytes > min(
            self.file_transfer_global_max_bytes,
            self.file_transfer_user_max_bytes,
            self.file_transfer_agent_max_bytes,
        ):
            raise ValueError("FILE_TRANSFER_MAX_FILE_BYTES exceeds a spool byte quota")
        if self.file_transfer_chunk_bytes > 1024 * 1024:
            raise ValueError("FILE_TRANSFER_CHUNK_BYTES cannot exceed 1 MiB")
        if (
            self.api_workers is not None
            and self.api_workers > 1
            and not self.file_transfer_shared
        ):
            raise ValueError(
                "multi-worker TargetHub requires a shared persistent FILE_TRANSFER_DIR"
            )
        return self

    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
