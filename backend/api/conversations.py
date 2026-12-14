"""Private conversations are readable and removable only by their owner."""

from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, Response


from backend.auth.clerk import AuthenticatedClerkUser
from backend.memory import user_memory as memory
from backend.memory.jobs import wake
from backend.users.repository import get_or_create_user
from backend.users.private_data import (
    delete_conversation,
    ensure_owns_conversation,
    list_conversations,
    read_conversation,
)

router = APIRouter()


@router.get("/api/conversations")
def conversations(clerk_id: AuthenticatedClerkUser, response: Response, limit: int = 30) -> dict:
    response.headers["Cache-Control"] = "no-store"
    if not 1 <= limit <= 50:
        raise HTTPException(status_code=422, detail="查询数量超出范围")
    user_id = get_or_create_user(clerk_id)
    return {"conversations": list_conversations(user_id, limit)}


@router.get("/api/conversations/{conversation_id}")
def conversation(clerk_id: AuthenticatedClerkUser, conversation_id: UUID, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return read_conversation(get_or_create_user(clerk_id), conversation_id)


@router.delete("/api/conversations/{conversation_id}", status_code=204)
def delete_private_conversation(
    clerk_id: AuthenticatedClerkUser, conversation_id: UUID, background_tasks: BackgroundTasks
) -> None:
    user_id = get_or_create_user(clerk_id)
    with memory.memory_mutation_lock():
        ensure_owns_conversation(user_id, conversation_id)
        try:
            memory.remove_conversation_memories(user_id, conversation_id)
        except Exception:
            raise HTTPException(status_code=503, detail="记忆清理失败，已保留来源，请重试") from None
        delete_conversation(user_id, conversation_id)
    background_tasks.add_task(wake)


@router.get("/api/memories")
def memories(clerk_id: AuthenticatedClerkUser, response: Response) -> dict:
    """The memory list is private, even when extraction is disabled."""

    user_id = get_or_create_user(clerk_id)
    response.headers["Cache-Control"] = "no-store"
    try:
        return {"memories": memory.list_private_memories(user_id)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="记忆服务暂时不可用") from exc


@router.delete("/api/memories")
def clear_memories(clerk_id: AuthenticatedClerkUser, response: Response) -> dict:
    user_id = get_or_create_user(clerk_id)
    response.headers["Cache-Control"] = "no-store"
    try:
        deleted = memory.delete_all_private_memories(user_id)
        return {"deleted": deleted, "memory_opt_in": False}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="记忆删除未全部完成，请重试") from exc


@router.delete("/api/memories/{memory_id}", status_code=204)
def remove_memory(
    memory_id: UUID, clerk_id: AuthenticatedClerkUser, background_tasks: BackgroundTasks,
) -> None:
    user_id = get_or_create_user(clerk_id)
    try:
        deleted = memory.delete_memory(user_id, memory_id)
    except Exception:
        raise HTTPException(status_code=503, detail="记忆删除失败，请重试") from None
    if not deleted:
        raise HTTPException(status_code=404, detail="记忆不存在")
    background_tasks.add_task(wake)
