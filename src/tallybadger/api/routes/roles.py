"""Roles admin (#331): the Permission catalogue, and create, edit and delete custom Roles."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel

from tallybadger.auth.access import acting_auth_service, needs, requires
from tallybadger.auth.permissions import UnknownPermissionError, catalogue
from tallybadger.auth.service import (
    AuthService,
    BuiltInRoleError,
    RoleExistsError,
    RoleInUseError,
    RoleNameError,
    RoleNotFoundError,
    SignedInUser,
)

router = APIRouter(tags=["roles"])


@router.get("/permissions", dependencies=needs("roles:manage"))
def list_permissions() -> list[dict]:
    return catalogue()


@router.get("/roles", dependencies=needs("roles:manage"))
def list_roles(auth: AuthService = Depends(acting_auth_service)) -> list[dict]:
    return auth.list_roles()


class RoleCreateRequest(BaseModel):
    name: str
    permissions: list[str]


@router.post("/roles", status_code=status.HTTP_201_CREATED)
def create_role(
    body: RoleCreateRequest,
    user: SignedInUser = Depends(requires("roles:manage")),
    auth: AuthService = Depends(acting_auth_service),
) -> dict:
    with _role_errors():
        return auth.create_role(body.name, body.permissions, by=user.username)


class RoleUpdateRequest(BaseModel):
    name: str | None = None
    permissions: list[str] | None = None


@router.patch("/roles/{role_id}")
def update_role(
    role_id: int,
    body: RoleUpdateRequest,
    user: SignedInUser = Depends(requires("roles:manage")),
    auth: AuthService = Depends(acting_auth_service),
) -> dict:
    with _role_errors():
        return auth.update_role(role_id, name=body.name, permissions=body.permissions, by=user.username)


@router.delete("/roles/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_role(
    role_id: int,
    user: SignedInUser = Depends(requires("roles:manage")),
    auth: AuthService = Depends(acting_auth_service),
) -> Response:
    with _role_errors():
        auth.delete_role(role_id, by=user.username)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@contextmanager
def _role_errors() -> Iterator[None]:
    try:
        yield
    except RoleNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except (RoleExistsError, BuiltInRoleError, RoleInUseError) as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (RoleNameError, UnknownPermissionError) as exc:
        raise HTTPException(422, str(exc)) from exc
