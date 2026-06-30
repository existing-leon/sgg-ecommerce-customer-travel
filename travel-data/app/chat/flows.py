"""配置驱动的任务流程定义。

每个流程声明：所需槽位（按收集顺序）、每个槽位的提示语与校验、确认步、执行动作、
成功/失败回复模板。新增任务流程只需在此追加一条 :class:`FlowDef`（非功能-可扩展性），
无需改动引擎主流程。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from . import actions


@dataclass
class SlotDef:
    name: str
    label: str
    prompt: str
    required: bool = True
    # 校验函数：输入文本 -> (值 or None, 错误提示)
    extract: Callable[[str], Any] | None = None
    # 该槽位是否需要向用户澄清（确认类槽位）
    confirm: bool = False
    options: list[tuple[str, str]] | None = None  # (展示文案, 值)


@dataclass
class FlowDef:
    flow_id: str
    label: str
    intent: str
    slots: list[SlotDef]
    action: Callable[..., dict[str, Any]]
    # 动作参数名 -> 槽位名的映射
    action_args: dict[str, str]
    confirm_before_action: bool = False
    confirm_prompt: str = ""
    intro: str = ""
    success_extra: str = ""

    def slot_names(self) -> list[str]:
        return [s.name for s in self.slots]

    def slot_by_name(self, name: str) -> SlotDef | None:
        for s in self.slots:
            if s.name == name:
                return s
        return None

    def next_missing_slot(self, filled: dict[str, Any]) -> SlotDef | None:
        for s in self.slots:
            if s.required and not filled.get(s.name):
                return s
        return None


from .slots import (
    extract_order_no, extract_refund_type, extract_ticket_type, is_yes, is_no,
)


def _extract_reason(text: str) -> Any:
    # 退款原因/问题描述：直接取整段非空文本
    t = (text or "").strip()
    return t if t else None


# ===== 流程定义 =====
QUERY_ORDER_FLOW = FlowDef(
    flow_id="query_order",
    label="订单状态查询",
    intent="query_order",
    intro="好的，我帮您查询订单。",
    slots=[
        SlotDef(
            name="order_no", label="订单号",
            prompt="请提供订单号（形如 ORD 开头的编号），或直接回复订单号。",
            extract=extract_order_no,
        ),
    ],
    action_args={"order_no": "order_no"},
    action=lambda order_no, user_id, **_: actions.query_order(order_no, user_id),
)

QUERY_TRAVEL_FLOW = FlowDef(
    flow_id="query_travel",
    label="出行信息查询",
    intent="query_travel",
    intro="好的，我帮您查询出行安排。",
    slots=[
        SlotDef(
            name="order_no", label="订单号",
            prompt="请提供要查询出行的订单号；如需查某天的行程，也可直接告诉我日期。",
            extract=extract_order_no,
        ),
    ],
    action_args={"order_no": "order_no", "date": "date"},
    action=lambda order_no, user_id, date=None, **_: actions.query_travel(order_no, user_id, date),
)

APPLY_REFUND_FLOW = FlowDef(
    flow_id="apply_refund",
    label="退款申请",
    intent="apply_refund",
    intro="好的，我来协助您办理退款。",
    slots=[
        SlotDef(
            name="order_no", label="订单号",
            prompt="请提供需要退款的订单号。",
            extract=extract_order_no,
        ),
        SlotDef(
            name="refund_type", label="退款类型",
            prompt="您希望全额退款还是部分退款？（回复：全额 / 部分）",
            extract=extract_refund_type,
            options=[("全额退款", "full"), ("部分退款", "partial")],
        ),
        SlotDef(
            name="reason", label="退款原因",
            prompt="请简要说明退款原因（例如：行程取消、房间不满意等）。",
            extract=_extract_reason,
        ),
    ],
    action_args={"order_no": "order_no", "reason": "reason", "refund_type": "refund_type"},
    confirm_before_action=True,
    confirm_prompt="请确认是否提交退款申请？（回复：确认 / 取消）",
    action=lambda order_no, reason, refund_type, user_id, **_:
        actions.create_refund(order_no, reason or "用户申请退款", refund_type, user_id),
)

SUBMIT_WORKORDER_FLOW = FlowDef(
    flow_id="submit_workorder",
    label="工单提交",
    intent="submit_workorder",
    intro="好的，我来为您创建工单，由人工客服跟进。",
    slots=[
        SlotDef(
            name="ticket_type", label="工单类型",
            prompt="这是哪类问题？售后 / 投诉 / 退款 / 咨询",
            extract=extract_ticket_type,
            options=[("售后", "after_sale"), ("投诉", "complaint"),
                     ("退款", "refund"), ("咨询", "consultation")],
        ),
        SlotDef(
            name="order_no", label="关联订单号",
            prompt="请提供关联的订单号（如不涉及具体订单可回复“无”）。",
            extract=lambda t: (None if (t or "").strip() in ("无", "没有", "无订单") else extract_order_no(t)),
            required=False,
        ),
        SlotDef(
            name="description", label="问题描述",
            prompt="请详细描述您遇到的问题。",
            extract=_extract_reason,
        ),
    ],
    action_args={"ticket_type": "ticket_type", "description": "description",
                 "order_no": "order_no"},
    confirm_before_action=True,
    confirm_prompt="请确认是否提交工单？（回复：确认 / 取消）",
    action=lambda ticket_type, description, order_no, user_id, session_id=None, **_:
        actions.create_work_order(user_id, ticket_type or "after_sale",
                                  description or "用户提交问题", order_no, session_id),
)

FLOWS: list[FlowDef] = [
    QUERY_ORDER_FLOW,
    QUERY_TRAVEL_FLOW,
    APPLY_REFUND_FLOW,
    SUBMIT_WORKORDER_FLOW,
]

FLOWS_BY_ID: dict[str, FlowDef] = {f.flow_id: f for f in FLOWS}
FLOWS_BY_INTENT: dict[str, FlowDef] = {f.intent: f for f in FLOWS}


def get_flow_by_intent(intent: str) -> FlowDef | None:
    return FLOWS_BY_INTENT.get(intent)


def get_flow(flow_id: str) -> FlowDef | None:
    return FLOWS_BY_ID.get(flow_id)


def fill_slot(slot: SlotDef, text: str) -> tuple[Any, str | None]:
    """用 slot.extract 抽取文本，返回 (值, 错误提示)。"""
    if slot.extract is None:
        return text.strip(), None
    value = slot.extract(text)
    if slot.required and (value is None or value == ""):
        return None, f"未识别到有效的「{slot.label}」，请重新提供。"
    return value, None


def execute_action(flow: FlowDef, filled: dict[str, Any], user_id: int,
                   session_id: str | None) -> dict[str, Any]:
    """根据 flow.action_args 装配参数并调用动作。"""
    kwargs: dict[str, Any] = {"user_id": user_id, "session_id": session_id}
    for arg_name, slot_name in flow.action_args.items():
        kwargs[arg_name] = filled.get(slot_name)
    # 处理“无”订单号：传 None
    return flow.action(**kwargs)
