from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ScanBackendKind = Literal["stub", "hplip"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TALLYBADGER_",
        env_file=".env",
        extra="ignore",
    )

    port: int = 8080
    db_port: int = 5432
    database_url: str = ""
    frontend_host: str = "127.0.0.1"
    frontend_port: int = 5173
    cors_allowed_origins: list[str] = []
    scan_backend: ScanBackendKind = "stub"
    scanner_device_uri: str | None = None
    ui_dir: Path | None = None
    sql_dir: Path | None = None
    release: str = "dev"
    instance_name: str = "TallyBadger"
    instance_kind: Literal["prod", "uat"] = "uat"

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
        return [
            f"http://{self.frontend_host}:{self.frontend_port}",
            f"http://localhost:{self.frontend_port}",
            f"http://[::1]:{self.frontend_port}",
        ]


@lru_cache
def get_settings() -> Settings:
    return Settings()
