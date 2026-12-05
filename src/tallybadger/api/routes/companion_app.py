"""The Companion app APK this Instance's release bundles, for phones to install and update from (#375)."""

import json
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from tallybadger.core.config import get_settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/companion-app", tags=["companion-app"])

APK_NAME = "tallybadger-companion.apk"
VERSION_NAME = "tallybadger-companion-version.json"
APK_MEDIA_TYPE = "application/vnd.android.package-archive"


def _bundled() -> tuple[Path, dict]:
    """The bundled APK and its version, or 404 when not bundled, or 500 naming the broken file or field."""
    directory = get_settings().companion_app_dir
    if not directory:
        raise HTTPException(404, "This Instance bundles no Companion app (no Companion app directory is configured).")
    apk, metadata = directory / APK_NAME, directory / VERSION_NAME
    for path in (apk, metadata):
        if not path.is_file():
            raise HTTPException(404, f"This Instance bundles no Companion app: {path} is missing.")
    try:
        version = json.loads(metadata.read_text())
    except ValueError:
        raise _broken(f"{metadata} is not valid JSON.") from None
    if not isinstance(version, dict):
        raise _broken(f"{metadata} must hold a JSON object with version_name and version_code.")
    try:
        name = str(version["version_name"])
    except KeyError:
        raise _broken(f"{metadata} has no version_name.") from None
    try:
        code = int(version["version_code"])
    except KeyError:
        raise _broken(f"{metadata} has no version_code.") from None
    except (TypeError, ValueError):
        raise _broken(f"{metadata} has a version_code that is not a whole number.") from None
    return apk, {"version_name": name, "version_code": code}


def _broken(message: str) -> HTTPException:
    logger.error("Companion app bundle is unusable: %s", message)
    return HTTPException(500, f"The bundled Companion app is unusable: {message}")


@router.get("/apk")
def apk() -> FileResponse:
    path, version = _bundled()
    return FileResponse(
        path, media_type=APK_MEDIA_TYPE,
        filename=f"tallybadger-companion-{version['version_name']}.apk",
    )


@router.get("/version")
def version() -> dict:
    return _bundled()[1]
