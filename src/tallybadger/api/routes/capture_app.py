"""The Capture app APK this Instance's release bundles, for phones to install and update from (#375)."""

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from tallybadger.core.config import get_settings

router = APIRouter(prefix="/capture-app", tags=["capture-app"])

APK_NAME = "tallybadger-capture.apk"
VERSION_NAME = "tallybadger-capture-version.json"
APK_MEDIA_TYPE = "application/vnd.android.package-archive"


def _bundled() -> tuple[Path, dict]:
    directory = get_settings().capture_app_dir
    apk = directory / APK_NAME if directory else None
    metadata = directory / VERSION_NAME if directory else None
    if not (apk and metadata and apk.is_file() and metadata.is_file()):
        raise HTTPException(404, "This Instance bundles no Capture app.")
    try:
        version = json.loads(metadata.read_text())
        return apk, {"version_name": str(version["version_name"]), "version_code": int(version["version_code"])}
    except (ValueError, KeyError, TypeError):
        raise HTTPException(404, "This Instance bundles no Capture app.") from None


@router.get("/apk")
def apk() -> FileResponse:
    path, version = _bundled()
    return FileResponse(
        path, media_type=APK_MEDIA_TYPE,
        filename=f"tallybadger-capture-{version['version_name']}.apk",
    )


@router.get("/version")
def version() -> dict:
    return _bundled()[1]
