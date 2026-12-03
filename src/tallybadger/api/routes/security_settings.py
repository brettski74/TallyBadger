"""Security settings (#334): the password policy and Session lifetimes.

Reading needs ``security-settings:read``; changing needs ``security-settings:update`` (#331).
"""

from __future__ import annotations

import math

from fastapi import APIRouter, Depends, HTTPException

from pydantic import BaseModel, ConfigDict

from tallybadger.auth.access import needs
from tallybadger.auth.security_settings import SecuritySettings, SecuritySettingsError
from tallybadger.auth.service import AuthService, get_auth_service

router = APIRouter(tags=["security-settings"])


class SecuritySettingsOut(BaseModel):
    password_min_length: int
    password_history: int
    password_attacker: str
    password_crack_time: str
    session_idle_timeout: str
    session_max_lifetime: str
    password_required_log10: float


class SecuritySettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password_min_length: int | None = None
    password_history: int | None = None
    password_attacker: str | None = None
    password_crack_time: str | None = None
    session_idle_timeout: str | None = None
    session_max_lifetime: str | None = None


def _out(settings: SecuritySettings) -> SecuritySettingsOut:
    return SecuritySettingsOut(
        **settings.as_dict(),
        password_required_log10=math.log10(settings.policy.required_guesses),
    )


@router.get("/security-settings", response_model=SecuritySettingsOut, dependencies=needs("security-settings:read"))
def get_security_settings(auth: AuthService = Depends(get_auth_service)) -> SecuritySettingsOut:
    return _out(auth.security_settings())


@router.patch("/security-settings", response_model=SecuritySettingsOut,
              dependencies=needs("security-settings:update"))
def update_security_settings(
    body: SecuritySettingsUpdate, auth: AuthService = Depends(get_auth_service)
) -> SecuritySettingsOut:
    try:
        return _out(auth.update_security_settings(**body.model_dump(exclude_none=True)))
    except SecuritySettingsError as exc:
        raise HTTPException(422, str(exc)) from exc
