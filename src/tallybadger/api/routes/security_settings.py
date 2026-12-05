"""Security settings (#334): the password policy and Session lifetimes.

Reading needs ``security-settings:read``; changing needs ``security-settings:update`` (#331).
"""

from __future__ import annotations

import math
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException

from pydantic import BaseModel, ConfigDict

from tallybadger.audit import Audited
from tallybadger.auth.access import acting_auth_service, needs
from tallybadger.auth.security_settings import SecuritySettings, SecuritySettingsError
from tallybadger.auth.service import AuthService

router = APIRouter(tags=["security-settings"])


class SecuritySettingsOut(Audited):
    password_min_length: int
    password_history: int
    password_attacker: str
    password_crack_time: str
    session_idle_timeout: str
    session_max_lifetime: str
    password_required_log10: float
    created_at: datetime | None = None
    updated_at: datetime | None = None


class SecuritySettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password_min_length: int | None = None
    password_history: int | None = None
    password_attacker: str | None = None
    password_crack_time: str | None = None
    session_idle_timeout: str | None = None
    session_max_lifetime: str | None = None


def _out(settings: SecuritySettings, audit: dict) -> SecuritySettingsOut:
    return SecuritySettingsOut(
        **settings.as_dict(),
        **audit,
        password_required_log10=math.log10(settings.policy.required_guesses),
    )


@router.get("/security-settings", response_model=SecuritySettingsOut, dependencies=needs("security-settings:read"))
def get_security_settings(auth: AuthService = Depends(acting_auth_service)) -> SecuritySettingsOut:
    return _out(auth.security_settings(), auth.security_settings_audit())


@router.patch("/security-settings", response_model=SecuritySettingsOut,
              dependencies=needs("security-settings:update"))
def update_security_settings(
    body: SecuritySettingsUpdate, auth: AuthService = Depends(acting_auth_service)
) -> SecuritySettingsOut:
    try:
        settings = auth.update_security_settings(**body.model_dump(exclude_none=True))
    except SecuritySettingsError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _out(settings, auth.security_settings_audit())
