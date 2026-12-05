"""User API keys (#333): create, list and revoke keys that let programs act for a User.

Creating and listing your own keys needs ``api-keys:create``; everyone's keys
(``?all=true``, revoking another User's key) need ``users:manage``, which alone suffices.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel

from tallybadger import tls
from tallybadger.auth.access import acting_auth_service, requires, requires_any
from tallybadger.auth.permissions import UnknownPermissionError
from tallybadger.auth.service import (
    ApiKeyAccessError,
    ApiKeyExistsError,
    ApiKeyInvalidError,
    ApiKeyNotFoundError,
    AuthService,
    SignedInUser,
    SystemApiKeyError,
)
from tallybadger.core.config import get_settings

router = APIRouter(prefix="/api-keys", tags=["api-keys"])


class ApiKeyCreateRequest(BaseModel):
    name: str
    permissions: list[str]
    expires_at: datetime | None = None


@router.post("", status_code=status.HTTP_201_CREATED)
def create_api_key(
    body: ApiKeyCreateRequest,
    user: SignedInUser = Depends(requires("api-keys:create")),
    auth: AuthService = Depends(acting_auth_service),
) -> dict:
    """The response carries ``secret`` this once; only its SHA-256 is stored.

    It also carries ``public_key_sha256``, the SHA-256 of the public key of the certificate this app serves
    (null when it holds none, e.g. behind a proxy), so the desktop can build the phone pairing QR.
    """
    try:
        created = _public(auth.create_api_key(user, body.name, body.permissions, body.expires_at))
        return {**created, "public_key_sha256": tls.leaf_public_key_sha256(get_settings().tls_dir)}
    except (ApiKeyInvalidError, UnknownPermissionError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except ApiKeyExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.get("")
def list_api_keys(
    all: bool = False,
    user: SignedInUser = Depends(requires_any("api-keys:create", "users:manage")),
    auth: AuthService = Depends(acting_auth_service),
) -> list[dict]:
    needed = "users:manage" if all else "api-keys:create"
    if needed not in user.permissions:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Missing permission {needed}.")
    return [_public(k) for k in auth.list_api_keys(None if all else user.user_id)]


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_api_key(
    key_id: int,
    user: SignedInUser = Depends(requires_any("api-keys:create", "users:manage")),
    auth: AuthService = Depends(acting_auth_service),
) -> Response:
    try:
        auth.revoke_api_key(key_id, user)
    except ApiKeyNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ApiKeyAccessError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    except SystemApiKeyError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _public(key: dict) -> dict:
    return {k: v for k, v in key.items() if k != "user_id"}
