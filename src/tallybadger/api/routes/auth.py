"""Sign in, sign out, who am I, check and change my password (#327, #334)."""

from __future__ import annotations

import math

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel

from tallybadger.auth.access import (
    SESSION_COOKIE,
    acting_auth_service,
    public,
    refuse_cross_origin,
    signed_in_password_due,
)
from tallybadger.auth.passwords import PasswordPolicyError
from tallybadger.auth.service import (
    AuthService,
    LoginThrottled,
    SignedInUser,
    WrongPasswordError,
    get_auth_service,
)
from tallybadger.core.config import get_settings

router = APIRouter(prefix="/auth", tags=["auth"])


class Identity(BaseModel):
    username: str
    role: str | None
    permissions: list[str]
    must_change_password: bool


class LoginRequest(BaseModel):
    username: str
    password: str


class PasswordCheckRequest(BaseModel):
    password: str
    username: str | None = None


class PasswordCheckResult(BaseModel):
    acceptable: bool
    guesses_log10: float
    required_log10: float
    strength: str
    warning: str
    suggestions: list[str]


class PasswordChangeRequest(BaseModel):
    current_password: str = ""
    new_password: str


@router.post("/login", response_model=Identity, dependencies=[Depends(public)])
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    auth: AuthService = Depends(get_auth_service),
) -> dict:
    refuse_cross_origin(request, required=False)
    try:
        result = auth.login(
            body.username,
            body.password,
            ip=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
    except LoginThrottled as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            str(exc),
            headers={"Retry-After": str(math.ceil(exc.retry_after.total_seconds()))},
        ) from exc
    if result is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password.")
    token, user = result
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(auth.security_settings().max_lifetime.total_seconds()),
        path="/",
        httponly=True,
        samesite="strict",
        secure=get_settings().tls != "off",
    )
    return user.identity()


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    response: Response,
    user: SignedInUser = Depends(signed_in_password_due),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    auth.logout(user)
    response.status_code = status.HTTP_204_NO_CONTENT
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.get("/me", response_model=Identity)
def me(user: SignedInUser = Depends(signed_in_password_due)) -> dict:
    return user.identity()


@router.post("/password", response_model=Identity)
def change_password(
    body: PasswordChangeRequest,
    user: SignedInUser = Depends(signed_in_password_due),
    auth: AuthService = Depends(acting_auth_service),
) -> dict:
    try:
        return auth.change_own_password(user, body.current_password, body.new_password).identity()
    except WrongPasswordError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except PasswordPolicyError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/password-check", response_model=PasswordCheckResult)
def check_password(
    body: PasswordCheckRequest,
    user: SignedInUser = Depends(signed_in_password_due),
    auth: AuthService = Depends(get_auth_service),
) -> dict:
    """Live feedback on a new password: the same check every password write runs.

    ``username`` scores the password for another User (an admin's password reset) and needs
    ``users:manage``; naming yourself is always allowed.
    """
    target = (body.username or user.username).strip().lower()
    if target != user.username and "users:manage" not in user.permissions:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Missing permission users:manage.")
    result = auth.check_password(target, body.password, history=target == user.username)
    return {
        "acceptable": result.acceptable,
        "guesses_log10": result.guesses_log10,
        "required_log10": result.required_log10,
        "strength": result.strength,
        "warning": result.warning,
        "suggestions": result.suggestions,
    }
