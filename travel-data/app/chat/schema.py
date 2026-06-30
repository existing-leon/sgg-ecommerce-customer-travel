"""智能客服接口与领域数据模型。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ChatObjectAttribute(BaseModel):
    """业务对象卡片的单个展示字段。"""

    label: str
    value: Any


class ChatObject(BaseModel):
    """业务对象消息：旅客发送一个订单/产品对象，或客服返回结构化卡片。"""

    id: str | int | None = None
    type: str = Field(description="对象类型：order / product / refund / work_order / faq / list")
    title: str | None = None
    subtitle: str | None = None
    attributes: list[ChatObjectAttribute] | None = None
    items: list["ChatObject"] | None = None


ChatObject.model_rebuild()


class UserMessageIn(BaseModel):
    """用户发来的消息：可为纯文本，也可附带业务对象。"""

    sessionId: str | None = Field(default=None, description="会话 ID；为空时自动新建会话。")
    text: str = Field(default="", description="文本内容")
    object: ChatObject | None = Field(
        default=None,
        description="业务对象消息（如旅客发送一个订单或产品对象），收到后会自动提取并匹配槽位。",
    )
    stream: bool = Field(default=False, description="是否使用 SSE 流式返回。")


class BotMessageOut(BaseModel):
    """客服回复：文本 + 可选结构化对象（卡片/列表）。"""

    text: str
    intent: str | None = None
    object: ChatObject | None = None
    suggestions: list[str] | None = None
    quickReplies: list[dict[str, Any]] | None = None


class ChatResponse(BaseModel):
    """非流式对话响应。"""

    sessionId: str
    messageId: str
    messages: list[BotMessageOut]
    state: dict[str, Any]


class SessionSummary(BaseModel):
    sessionId: str
    userId: int
    title: str | None
    messageCount: int
    createdAt: str | None
    updatedAt: str | None
    closedAt: str | None


class SessionStateOut(BaseModel):
    """当前会话状态：激活任务、已收集槽位、暂存任务栈。"""

    sessionId: str
    activeTask: dict[str, Any] | None
    interruptedTasks: list[dict[str, Any]]
    lastIntent: str | None
