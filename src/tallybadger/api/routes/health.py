from fastapi import APIRouter

from tallybadger.core.config import get_settings

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, str]:
    settings = get_settings()
    return {
        "status": "ok",
        "app": "TallyBadger",
        "release": settings.release,
        "instance_name": settings.instance_name,
        "instance_kind": settings.instance_kind,
    }
