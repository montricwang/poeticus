"""Minimal signed-in identity endpoint; public reading stays unauthenticated."""

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, StrictBool

from backend import config
from backend.auth.clerk import AuthenticatedClerkUser
from backend.users.repository import get_or_create_user
from backend.users.private_data import get_memory_opt_in, set_memory_opt_in
from backend.memory import storage
from backend.memory.user_memory import memory_mutation_lock

router = APIRouter()


@router.get("/api/auth/me")
def current_user(clerk_user_id: AuthenticatedClerkUser, response: Response) -> dict[str, str]:
    """Verify the signed-in identity without mutating account data."""
    response.headers["Cache-Control"] = "no-store"
    return {"clerk_user_id": clerk_user_id}


@router.post("/api/auth/session")
def register_session(
    clerk_user_id: AuthenticatedClerkUser,
    response: Response,
    request: Request,
) -> dict[str, str | bool]:
    """Idempotently provision a stable private user ID after Clerk verification."""
    response.headers["Cache-Control"] = "no-store"
    user_id = get_or_create_user(clerk_user_id)
    request.state.authenticated_user_id = str(user_id)
    return {
        "user_id": str(user_id),
        "clerk_user_id": clerk_user_id,
        "memory_opt_in": get_memory_opt_in(user_id),
        "memory_available": config.USER_MEMORY_ENABLED,
    }

class MemoryPreference(BaseModel):
    enabled: StrictBool


@router.put("/api/auth/memory-preference")
def update_memory_preference(
    preference: MemoryPreference, clerk_id: AuthenticatedClerkUser,
    response: Response,
) -> dict[str, bool]:
    """Never let a client set memory consent for another user."""
    response.headers["Cache-Control"] = "no-store"
    user_id = get_or_create_user(clerk_id)
    with memory_mutation_lock():
        # 重新授权时切断上一次授权期间的 SDK 近期对话，不回填此前的提问。
        if preference.enabled and not get_memory_opt_in(user_id):
            try:
                storage.discard_unpublished(user_id)
                storage.clear_history(user_id, [], None)
            except Exception:
                raise HTTPException(status_code=503, detail="记忆存储不可用，未开启记忆") from None
        return {"memory_opt_in": set_memory_opt_in(user_id, preference.enabled)}
