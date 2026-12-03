"""Users admin (#329): create Users with a temporary password, list, disable and reset them.

Every route needs ``users:manage`` (#331).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from tallybadger.auth.access import acting_auth_service, needs, requires
from tallybadger.auth.passwords import PasswordPolicyError, UsernameError
from tallybadger.auth.service import (
    AuthService,
    RoleNotFoundError,
    SignedInUser,
    SystemRoleError,
    SystemUserError,
    UserExistsError,
    UserNotFoundError,
)

router = APIRouter(prefix="/users", tags=["users"])


class UserCreateRequest(BaseModel):
    username: str
    password: str
    role_id: int


@router.post("", status_code=status.HTTP_201_CREATED)
def create_user(
    body: UserCreateRequest,
    user: SignedInUser = Depends(requires("users:manage")),
    auth: AuthService = Depends(acting_auth_service),
) -> dict:
    try:
        username = auth.create_user(body.username, body.password, must_change_password=True,
                                    role_id=body.role_id, by=user.username)
    except (UsernameError, PasswordPolicyError, RoleNotFoundError, SystemRoleError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except UserExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return auth.get_user(username)


@router.get("", dependencies=needs("users:manage"))
def list_users(auth: AuthService = Depends(acting_auth_service)) -> list[dict]:
    return auth.list_users()


class UserUpdateRequest(BaseModel):
    is_active: bool | None = None
    role_id: int | None = None


@router.patch("/{username}")
def update_user(
    username: str,
    body: UserUpdateRequest,
    user: SignedInUser = Depends(requires("users:manage")),
    auth: AuthService = Depends(acting_auth_service),
) -> dict:
    """Enable or disable a User and/or change their Role; a Role change ends their Sessions."""
    if body.is_active is False and username.strip().lower() == user.username:
        raise HTTPException(status.HTTP_409_CONFLICT, "You can't disable your own User.")
    with _user_errors():
        if body.role_id is not None:
            auth.set_role(username, body.role_id, by=user.username)
        if body.is_active is not None:
            auth.set_active(username, body.is_active, by=user.username)
    return auth.get_user(username)


class PasswordResetRequest(BaseModel):
    password: str


@router.post("/{username}/password")
def reset_password(
    username: str,
    body: PasswordResetRequest,
    user: SignedInUser = Depends(requires("users:manage")),
    auth: AuthService = Depends(acting_auth_service),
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
    except (PasswordPolicyError, RoleNotFoundError, SystemRoleError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
