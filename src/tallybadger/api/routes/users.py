"""Users admin (#329): create Users with a temporary password, list, disable and reset them.

Every signed-in User may use these until Roles put them behind ``users:manage`` (#331).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from tallybadger.auth.access import signed_in
from tallybadger.auth.passwords import PasswordPolicyError, UsernameError
from tallybadger.auth.service import (
    AuthService,
    SignedInUser,
    SystemUserError,
    UserExistsError,
    UserNotFoundError,
    get_auth_service,
)

router = APIRouter(prefix="/users", tags=["users"])


class UserCreateRequest(BaseModel):
    username: str
    password: str


@router.post("", status_code=status.HTTP_201_CREATED)
def create_user(
    body: UserCreateRequest,
    user: SignedInUser = Depends(signed_in),
    auth: AuthService = Depends(get_auth_service),
) -> dict:
    try:
        username = auth.create_user(body.username, body.password, must_change_password=True,
                                    by=user.username)
    except (UsernameError, PasswordPolicyError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except UserExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return auth.get_user(username)


@router.get("", dependencies=[Depends(signed_in)])
def list_users(auth: AuthService = Depends(get_auth_service)) -> list[dict]:
    return auth.list_users()


class UserUpdateRequest(BaseModel):
    is_active: bool


@router.patch("/{username}")
def update_user(
    username: str,
    body: UserUpdateRequest,
    user: SignedInUser = Depends(signed_in),
    auth: AuthService = Depends(get_auth_service),
) -> dict:
    if not body.is_active and username.strip().lower() == user.username:
        raise HTTPException(status.HTTP_409_CONFLICT, "You can't disable your own User.")
    with _user_errors():
        auth.set_active(username, body.is_active, by=user.username)
    return auth.get_user(username)


class PasswordResetRequest(BaseModel):
    password: str


@router.post("/{username}/password")
def reset_password(
    username: str,
    body: PasswordResetRequest,
    user: SignedInUser = Depends(signed_in),
    auth: AuthService = Depends(get_auth_service),
) -> dict:
    with _user_errors():
        auth.reset_password(username, body.password, by=user.username)
    return auth.get_user(username)


@contextmanager
def _user_errors() -> Iterator[None]:
    try:
        yield
    except UserNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except SystemUserError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except PasswordPolicyError as exc:
        raise HTTPException(422, str(exc)) from exc
