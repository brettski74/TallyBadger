from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, EnvSettingsSource, SettingsConfigDict

ScanBackendKind = Literal["stub", "hplip"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TALLYBADGER_",
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,
    )

    base_port: int = Field(default=9080, ge=1, le=65526)
    database_url: str = ""
    service_api_key: str = ""
    frontend_host: str = "127.0.0.1"
    cors_allowed_origins: list[str] = []
    scan_backend: ScanBackendKind = "stub"
    scanner_device_uri: str | None = None
    ui_dir: Path | None = None
    sql_dir: Path | None = None
    companion_app_dir: Path | None = None
    release: str = "dev"
    instance_name: str = "TallyBadger"
    instance_kind: Literal["prod", "uat"] = "uat"
    tls: Literal["native", "proxy", "off"] = "native"
    tls_sans: str = ""
    tls_dir: Path = Path("/app/tls")

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings,
    ):
        for key in ("TALLYBADGER_PORT", "TALLYBADGER_FRONTEND_PORT", "TALLYBADGER_DB_PORT"):
            for source in (env_settings, dotenv_settings):
                if isinstance(source, EnvSettingsSource) and key.lower() in source.env_vars:
                    raise ValueError(f"Remove {key} from the environment or .env and set TALLYBADGER_BASE_PORT instead.")
        return init_settings, env_settings, dotenv_settings, file_secret_settings

    @property
    def frontend_port(self) -> int:
        return self.base_port

    @property
    def port(self) -> int:
        return self.base_port + 1

    @property
    def db_port(self) -> int:
        return self.base_port + 2

    @field_validator("instance_kind", mode="before")
    @classmethod
    def _resolve_instance_kind(cls, value: object) -> Literal["prod", "uat"]:
        return "prod" if value == "prod" else "uat"

    @model_validator(mode="after")
    def _default_database_url(self) -> "Settings":
        if not self.database_url:
            self.database_url = (
                f"postgresql://tallybadger:tallybadger@127.0.0.1:{self.db_port}/tallybadger"
            )
        return self

    def resolved_cors_allowed_origins(self) -> list[str]:
        if self.cors_allowed_origins:
            return self.cors_allowed_origins
        if self.tls != "off":
            return []
        return [
            f"http://{self.frontend_host}:{self.frontend_port}",
            f"http://localhost:{self.frontend_port}",
            f"http://[::1]:{self.frontend_port}",
        ]


@lru_cache
def get_settings() -> Settings:
    return Settings()
