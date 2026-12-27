import os
import re
import stat
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = Field(default="Receptionist + Outreach Agent Platform", min_length=1)
    environment: str = Field(default="development", min_length=1)
    log_level: str = "INFO"
    default_region: str = Field(default="US", min_length=1)
    deployment_region_id: str = Field(default="us-east-1", min_length=3, max_length=64)
    database_region_id: str | None = Field(default=None, max_length=64)
    redis_region_id: str | None = Field(default=None, max_length=64)
    # Legacy dispatcher configuration; protected HTTP routes use the authenticated principal.
    inbound_tenant_id: str = Field(default="tenant-1", min_length=1)
    # Optional trusted business scope for the lead-management API.
    lead_business_id: str | None = None

    # Local service addresses only; credentials belong in the environment or .env.
    database_url: str = "postgresql://localhost:5432/agent_platform"
    database_url_file: Path | None = None
    control_database_url: str | None = Field(default=None, repr=False)
    control_database_url_file: Path | None = None
    tenant_region_routing_enabled: bool = False
    # API-key verification and grants may be opted into from the separate control database (staging only).
    control_plane_api_keys_enabled: bool = False
    redis_url_file: Path | None = None
    provider_secrets_dir: Path | None = None
    # SHA-256 (hex) of the voice gateway service key. Only the hash is stored here; the
    # gateway Worker holds the key. Unset disables authenticated voice gateway routes (503).
    voice_gateway_key_sha256: str | None = Field(default=None, repr=False)
    worker_bootstrap_module: str | None = None
    cors_allowed_origins: list[str] = Field(default_factory=list)
    workflow_dry_run: bool = False
    # Global maintenance switch; absent configuration blocks new outreach submissions.
    outreach_submissions_enabled: bool = False
    # Staging-only human SMS composer; remains disabled unless explicitly enabled.
    conversation_sms_composer_enabled: bool = False
    optimization_min_sample_size: int = Field(default=30, ge=2, le=100000)
    optimization_confidence_threshold: float = Field(default=0.75, ge=0.5, le=1.0)
    optimization_dry_run: bool = False
    # Unmatched-sender persistence is opt-in; never store raw sender numbers.
    sms_unmatched_sender_persistence_enabled: bool = False
    sms_unmatched_sender_hmac_key: str | None = Field(default=None, repr=False)
    public_app_url: str = "http://localhost:3000"
    # Public scripted demo is hard-disabled unless explicitly enabled in staging.
    public_demo_chat_enabled: bool = False
    public_demo_tenant_id: str | None = None
    public_demo_business_id: str | None = None
    public_demo_allowed_origins: list[str] = Field(default_factory=list)

    # Required server-side HMAC key for workspace-session digests; no default.
    workspace_session_digest_key: str = Field(repr=False)
    # Platform-owned magic-link delivery; never use tenant outreach credentials.
    auth_email_api_key: str | None = Field(default=None, repr=False)
    auth_email_from_email: str | None = None
    auth_public_origin: str | None = None
    # Temporary staging-only owner access; disabled unless every guard is configured.
    staging_auth_bypass_enabled: bool = False
    staging_auth_bypass_token: str | None = Field(default=None, repr=False)
    staging_auth_bypass_email: str | None = None
    staging_auth_bypass_tenant_id: str | None = None
    auth_magic_link_ttl_seconds: int = Field(default=600, ge=120, le=1800)
    auth_login_ticket_ttl_seconds: int = Field(default=300, ge=60, le=900)
    auth_session_ttl_seconds: int = Field(default=43200, ge=3600, le=604800)
    # Deprecated local compatibility setting. The production worker no longer uses Redis.
    redis_url: str = "redis://localhost:6379/0"

    @field_validator("workspace_session_digest_key")
    @classmethod
    def validate_workspace_session_digest_key(cls, value: str) -> str:
        value = value.strip()
        if re.fullmatch(r"(?:[0-9a-fA-F]{2}){32,64}", value) is None:
            raise ValueError("must be hexadecimal encoding of at least 32 random bytes")
        return value.lower()

    @field_validator("sms_unmatched_sender_hmac_key")
    @classmethod
    def validate_sms_unmatched_sender_hmac_key(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        if len(value.encode("utf-8")) < 32:
            raise ValueError("must contain at least 32 bytes of high-entropy key material")
        return value

    @field_validator("app_name", "environment", "default_region", "inbound_tenant_id")
    @classmethod
    def validate_nonblank_values(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("lead_business_id")
    @classmethod
    def validate_optional_lead_business_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("voice_gateway_key_sha256")
    @classmethod
    def validate_voice_gateway_key_sha256(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("must be a 64-character hexadecimal SHA-256 digest")
        return value

    @field_validator("worker_bootstrap_module")
    @classmethod
    def validate_worker_bootstrap_module(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if not re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*", value):
            raise ValueError("must be a Python module path")
        return value

    @field_validator("deployment_region_id", "database_region_id", "redis_region_id")
    @classmethod
    def validate_region_ids(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().lower()
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+){1,5}", value):
            raise ValueError("must be a canonical deployment region ID")
        return value

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        value = value.strip().upper()
        allowed_levels = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if value not in allowed_levels:
            raise ValueError("must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL")
        return value

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        is_postgresql = parsed.scheme == "postgresql" or parsed.scheme.startswith("postgresql+")
        if not is_postgresql or not parsed.hostname or not parsed.path.strip("/"):
            raise ValueError("must be a PostgreSQL URL with a host and database name")
        return value

    @field_validator("control_database_url")
    @classmethod
    def validate_control_database_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        parsed = urlsplit(value)
        is_postgresql = parsed.scheme == "postgresql" or parsed.scheme.startswith("postgresql+")
        if not is_postgresql or not parsed.hostname or not parsed.path.strip("/"):
            raise ValueError("must be a PostgreSQL URL with a host and database name")
        return value

    @field_validator("redis_url")
    @classmethod
    def validate_redis_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"redis", "rediss"} or not parsed.hostname:
            raise ValueError("must be a redis:// or rediss:// URL with a host")
        if parsed.scheme == "rediss":
            query = parse_qs(parsed.query, keep_blank_values=True)
            if any(item != "required" for item in query.get("ssl_cert_reqs", [])):
                raise ValueError("Redis TLS must require certificate verification")
            if any(item.lower() not in {"true", "1", "yes"}
                   for item in query.get("ssl_check_hostname", [])):
                raise ValueError("Redis TLS must verify the server hostname")
        return value

    @field_validator("public_app_url")
    @classmethod
    def validate_public_app_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.query or parsed.fragment:
            raise ValueError("must be an HTTP(S) application URL without query or fragment")
        return value.rstrip("/")

    @field_validator("staging_auth_bypass_token")
    @classmethod
    def validate_staging_auth_bypass_token(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        if len(value) < 32:
            raise ValueError("must contain at least 32 characters")
        return value

    @field_validator("staging_auth_bypass_email")
    @classmethod
    def validate_staging_auth_bypass_email(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip().casefold()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("must be a valid email address")
        return value

    @field_validator("staging_auth_bypass_tenant_id")
    @classmethod
    def validate_staging_auth_bypass_tenant_id(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return value.strip()

    @field_validator("auth_email_api_key")
    @classmethod
    def validate_auth_email_api_key(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return value.strip()

    @field_validator("auth_email_from_email")
    @classmethod
    def validate_auth_email_from_email(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("must be a valid sender email address")
        return value

    @field_validator("auth_public_origin")
    @classmethod
    def validate_auth_public_origin(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        from urllib.parse import urlsplit
        parsed = urlsplit(value.strip())
        try:
            parsed.port
        except ValueError:
            raise ValueError("must be a valid public HTTP(S) origin") from None
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username or parsed.password or parsed.path not in {"", "/"}
                or parsed.query or parsed.fragment):
            raise ValueError("must be an exact public HTTP(S) origin without a path")
        if parsed.scheme == "http" and parsed.hostname.lower() not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("non-local authentication origins must use HTTPS")
        return f"{parsed.scheme.lower()}://{parsed.netloc}".rstrip("/")

    @field_validator("cors_allowed_origins")
    @classmethod
    def validate_cors_allowed_origins(cls, values: list[str]) -> list[str]:
        origins: list[str] = []
        for value in values:
            origin = value.strip()
            parsed = urlsplit(origin)
            try:
                parsed.port
            except ValueError:
                raise ValueError("CORS origins must be valid HTTP(S) origins") from None
            if (not origin or origin == "*" or parsed.scheme not in {"http", "https"}
                    or not parsed.hostname or parsed.username or parsed.password
                    or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
                raise ValueError("CORS origins must be exact HTTP(S) origins without paths or credentials")
            if parsed.scheme == "http" and parsed.hostname.lower() not in {
                "localhost", "127.0.0.1", "::1",
            }:
                raise ValueError("non-local CORS origins must use HTTPS")
            normalized = f"{parsed.scheme.lower()}://{parsed.netloc}".rstrip("/")
            if normalized not in origins:
                origins.append(normalized)
        return origins

    @field_validator("public_demo_allowed_origins")
    @classmethod
    def validate_public_demo_allowed_origins(cls, values: list[str]) -> list[str]:
        """Apply the same exact-origin validation used by the shared CORS policy."""
        return cls.validate_cors_allowed_origins(values)

def load_settings() -> Settings:
    """Load base dotenv, then environment-specific dotenv, then OS values."""
    base_settings = Settings()
    environment = os.environ.get("ENVIRONMENT", base_settings.environment).strip()
    environment_file = Path(f".env.{environment}")
    if environment_file.is_file():
        base_settings = Settings(_env_file=(Path(".env"), environment_file))
    secret_values = {}
    # Redis file loading remains for rolling back older images; current runtime
    # paths never read or connect to this setting.
    for env_name, field_name in (("DATABASE_URL_FILE", "database_url"),
                                 ("CONTROL_DATABASE_URL_FILE", "control_database_url"),
                                 ("REDIS_URL_FILE", "redis_url")):
        secret_file = os.environ.get(env_name) or getattr(base_settings, env_name.lower())
        if not secret_file:
            continue
        try:
            path = Path(secret_file)
            if path.is_symlink():
                raise OSError
            metadata = path.stat()
            if not stat.S_ISREG(metadata.st_mode):
                raise OSError
            if os.name != "nt":
                mode = stat.S_IMODE(metadata.st_mode)
                group_ids = set(os.getgroups()) | {os.getgid()}
                if (mode & 0o007 or mode & 0o222
                        or not mode & 0o400 and not (mode & 0o040 and metadata.st_gid in group_ids)):
                    raise OSError
            secret_value = path.read_text(encoding="utf-8").strip()
        except OSError:
            raise RuntimeError(f"{env_name} could not be read") from None
        if not secret_value:
            raise RuntimeError(f"{env_name} is empty")
        secret_values[field_name] = secret_value
    if secret_values:
        base_settings = Settings(**(base_settings.model_dump() | secret_values))
    if base_settings.environment.lower() == "production":
        database = urlsplit(base_settings.database_url)
        sslmode = parse_qs(database.query).get("sslmode", [""])[-1]
        if sslmode not in {"verify-full", "verify-ca"}:
            raise RuntimeError("production DATABASE_URL must require TLS certificate verification")
        if base_settings.database_url_file is None:
            raise RuntimeError("production DATABASE_URL must be supplied through DATABASE_URL_FILE")
        if base_settings.database_region_id != base_settings.deployment_region_id:
            raise RuntimeError("production database region must match DEPLOYMENT_REGION_ID")
        if (base_settings.tenant_region_routing_enabled
                and base_settings.control_database_url is not None
                and base_settings.control_database_url_file is None):
            raise RuntimeError("production CONTROL_DATABASE_URL must be supplied through CONTROL_DATABASE_URL_FILE")
        if base_settings.tenant_region_routing_enabled and base_settings.control_database_url:
            control = urlsplit(base_settings.control_database_url)
            control_sslmode = parse_qs(control.query).get("sslmode", [""])[-1]
            if control_sslmode not in {"verify-full", "verify-ca"}:
                raise RuntimeError("production CONTROL_DATABASE_URL must require TLS certificate verification")
    if (base_settings.database_region_id is not None
            and base_settings.database_region_id != base_settings.deployment_region_id):
        raise RuntimeError("database region must match DEPLOYMENT_REGION_ID")
    if base_settings.control_plane_api_keys_enabled:
        if base_settings.environment.lower() != "staging":
            raise RuntimeError("CONTROL_PLANE_API_KEYS_ENABLED is staging-only in this rollout")
        if not base_settings.control_database_url:
            raise RuntimeError("CONTROL_DATABASE_URL is required when control-plane API-key auth is enabled")
        regional = urlsplit(base_settings.database_url)
        control = urlsplit(base_settings.control_database_url)
        if ((regional.hostname or "").lower(), regional.port, regional.path) == (
            (control.hostname or "").lower(), control.port, control.path
        ):
            raise RuntimeError("control and regional databases must be separate")
    if base_settings.tenant_region_routing_enabled:
        if not base_settings.control_database_url:
            raise RuntimeError("CONTROL_DATABASE_URL is required when tenant region routing is enabled")
        if base_settings.database_region_id != base_settings.deployment_region_id:
            raise RuntimeError("regional database region must match DEPLOYMENT_REGION_ID")
        regional = urlsplit(base_settings.database_url)
        control = urlsplit(base_settings.control_database_url)
        if ((regional.hostname or "").lower(), regional.port, regional.path) == (
            (control.hostname or "").lower(), control.port, control.path
        ):
            raise RuntimeError("control and regional databases must be separate databases")
    return base_settings


settings = load_settings()
