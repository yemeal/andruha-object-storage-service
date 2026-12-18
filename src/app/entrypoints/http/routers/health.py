"""Process liveness and application-readiness routes."""

from fastapi import APIRouter, Request, Response, status

from app.infrastructure.storage_runtime import StorageRuntime

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
def ready(
    request: Request,
    response: Response,
) -> dict[str, str]:
    is_ready = bool(getattr(request.app.state, "ready", False))
    runtime = request.app.state.storage_runtime
    if is_ready and isinstance(runtime, StorageRuntime):
        is_ready = runtime.ready()
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {"status": "ready" if is_ready else "unavailable"}
