"""智能客服对话接口与会话管理。

- POST   /api/v1/chat/sessions            创建会话
- GET    /api/v1/chat/sessions            会话列表
- GET    /api/v1/chat/sessions/{id}       会话历史消息 + 状态
- GET    /api/v1/chat/sessions/{id}/state 当前会话状态
- DELETE /api/v1/chat/sessions/{id}       关闭会话
- POST   /api/v1/chat/messages            发送消息（非流式）
- POST   /api/v1/chat/messages/stream     发送消息（SSE 流式，逐字返回）
- GET    /api/v1/chat/sessions/{id}/traces 处理轨迹
- GET    /api/v1/chat/faq                 FAQ 列表
"""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Path, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..chat import engine, store
from ..chat.schema import (
    ChatResponse,
    SessionStateOut,
    SessionSummary,
    UserMessageIn,
)
from ..dependencies import get_current_user_id
from ..errors import bad_request, not_found
from ..utils import format_datetime

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])


# ---------------------------------------------------------------- 入参/出参模型

class CreateSessionRequest(BaseModel):
    title: str | None = Field(default=None, description="会话标题，默认“新会话”。")


class SessionCreated(BaseModel):
    sessionId: str
    userId: int
    title: str
    createdAt: str | None = None


class MessageListResponse(BaseModel):
    sessionId: str
    messages: list[dict[str, Any]]
    state: dict[str, Any]


class TraceListResponse(BaseModel):
    sessionId: str
    traces: list[dict[str, Any]]


# ---------------------------------------------------------------- 会话接口

@router.post("/sessions", response_model=SessionCreated)
def create_session(
    body: CreateSessionRequest | None = None,
    user_id: Annotated[int, Depends(get_current_user_id)] = ...,
):
    body = body or CreateSessionRequest()
    session = store.create_session(user_id, body.title)
    return SessionCreated(
        sessionId=session["session_id"], userId=user_id,
        title=session["title"], createdAt=format_datetime(session["created_at"]),
    )


@router.get("/sessions", response_model=list[SessionSummary])
def list_sessions(
    user_id: Annotated[int, Depends(get_current_user_id)] = ...,
):
    rows = store.list_sessions(user_id)
    return [
        SessionSummary(
            sessionId=r["session_id"], userId=int(r["user_id"]), title=r["title"],
            messageCount=int(r["message_count"]),
            createdAt=format_datetime(r["created_at"]),
            updatedAt=format_datetime(r["updated_at"]),
            closedAt=format_datetime(r["closed_at"]),
        )
        for r in rows
    ]


@router.get("/sessions/{session_id}", response_model=MessageListResponse)
def get_session(
    session_id: Annotated[str, Path(description="会话 ID。")],
    user_id: Annotated[int, Depends(get_current_user_id)] = ...,
):
    session = _ensure_session(session_id, user_id)
    messages = store.list_messages(session_id)
    return MessageListResponse(
        sessionId=session_id, messages=messages, state=session["state"],
    )


@router.get("/sessions/{session_id}/state", response_model=SessionStateOut)
def get_session_state(
    session_id: Annotated[str, Path(description="会话 ID。")],
    user_id: Annotated[int, Depends(get_current_user_id)] = ...,
):
    session = _ensure_session(session_id, user_id)
    state = session["state"]
    return SessionStateOut(
        sessionId=session_id,
        activeTask=state.get("active_task"),
        interruptedTasks=state.get("interrupted_tasks", []),
        lastIntent=state.get("last_intent"),
    )


@router.delete("/sessions/{session_id}")
def close_session(
    session_id: Annotated[str, Path(description="会话 ID。")],
    user_id: Annotated[int, Depends(get_current_user_id)] = ...,
):
    _ensure_session(session_id, user_id)
    from ..database import execute
    from ..utils import local_now
    execute(
        "UPDATE chat_sessions SET closed_at = %s WHERE session_id = %s AND user_id = %s",
        (local_now(), session_id, user_id),
    )
    return {"sessionId": session_id, "closed": True}


@router.get("/sessions/{session_id}/traces", response_model=TraceListResponse)
def list_traces(
    session_id: Annotated[str, Path(description="会话 ID。")],
    user_id: Annotated[int, Depends(get_current_user_id)] = ...,
    limit: Annotated[int, Query(description="返回条数，默认 20。")] = 20,
):
    _ensure_session(session_id, user_id)
    return TraceListResponse(
        sessionId=session_id, traces=store.list_traces(session_id, limit),
    )


# ---------------------------------------------------------------- 对话接口

@router.post("/messages", response_model=ChatResponse)
def send_message(
    body: UserMessageIn,
    user_id: Annotated[int, Depends(get_current_user_id)] = ...,
):
    result_dict = _handle_message(body, user_id)
    return ChatResponse(**result_dict)


@router.post("/messages/stream")
def send_message_stream(
    body: UserMessageIn,
    user_id: Annotated[int, Depends(get_current_user_id)] = ...,
):
    """SSE 流式：先逐字推送文本，再一次性推送结构化对象/状态/轨迹。"""
    result_dict = _handle_message(body, user_id)
    messages = result_dict["messages"]

    async def event_gen():
        for idx, msg in enumerate(messages):
            text = msg.get("text") or ""
            # 逐“字”分块（中文按字符），营造流式效果
            for ch in text:
                payload = {"type": "token", "index": idx, "token": ch}
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                await asyncio.sleep(0.012)
            # 该条消息的元信息（对象、建议、快捷回复）
            meta = {k: v for k, v in msg.items() if k != "text"}
            yield _sse({
                "type": "message", "index": idx,
                "text": text,
                "object": meta.get("object"),
                "suggestions": meta.get("suggestions"),
                "quickReplies": meta.get("quickReplies"),
                "intent": meta.get("intent"),
            })
            await asyncio.sleep(0.02)
        yield _sse({
            "type": "done",
            "sessionId": result_dict["sessionId"],
            "messageId": result_dict["messageId"],
            "state": result_dict["state"],
            "trace": result_dict.get("trace"),
        })

    return StreamingResponse(event_gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@router.get("/faq")
def list_faq():
    items = store.list_faq()
    return {
        "list": [
            {"id": it["id"], "category": it["category_code"],
             "question": it["question"], "answer": it["answer"]}
            for it in items
        ]
    }


# ---------------------------------------------------------------- 内部逻辑

def _ensure_session(session_id: str, user_id: int) -> dict[str, Any]:
    session = store.load_session(session_id)
    if session is None or int(session["user_id"]) != user_id:
        raise not_found("会话不存在")
    return session


def _handle_message(body: UserMessageIn, user_id: int) -> dict[str, Any]:
    text = (body.text or "").strip()
    obj = body.object.model_dump(exclude_none=True) if body.object else None
    if not text and not obj:
        raise bad_request("text 或 object 至少需要一个")

    # 会话
    if body.sessionId:
        session = _ensure_session(body.sessionId, user_id)
    else:
        session = store.create_session(user_id, title=(text[:16] + "…") if text else "新会话")

    session_id = session["session_id"]
    message_id = uuid.uuid4().hex

    # 落用户消息
    user_text = text if text else (f"[{obj.get('type','对象')}] {obj.get('title','')}" if obj else "")
    store.append_message(session_id, user_id, message_id, "user", text or None,
                         payload=obj if obj else None)

    # 引擎处理
    result = engine.process_turn(session, text, obj)
    state = result.new_state or session["state"]
    # 持久化状态
    title = None
    if not session.get("title") or session["title"] in ("新会话", None):
        title = (text[:16] + "…") if text else None
    store.save_session(session_id, state, title=title)

    # 落机器人消息 + 轨迹
    bot_messages_out: list[dict[str, Any]] = []
    for msg in result.messages:
        store.append_message(
            session_id, user_id, uuid.uuid4().hex, "bot",
            msg.get("text"), payload={"object": msg.get("object"),
                                       "suggestions": msg.get("suggestions"),
                                       "quickReplies": msg.get("quickReplies")},
            intent=msg.get("intent"),
        )
        bot_messages_out.append({k: v for k, v in msg.items() if v is not None})

    store.append_trace(session_id, user_id, message_id, result.trace)

    return {
        "sessionId": session_id,
        "messageId": message_id,
        "messages": bot_messages_out,
        "state": _public_state(state),
        "trace": result.trace,
    }


def _public_state(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "activeTask": state.get("active_task"),
        "interruptedTasks": state.get("interrupted_tasks", []),
        "lastIntent": state.get("last_intent"),
    }


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
