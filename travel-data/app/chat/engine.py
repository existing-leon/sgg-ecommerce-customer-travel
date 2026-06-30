"""对话编排引擎：意图识别 → 槽位收集 → 动作执行 → 回复生成 → 状态更新。

一次 turn 的处理闭环：用户提问 → 意图识别 → 业务查询/流程处理 → 生成回复 → 状态更新。
覆盖需求中的：槽位收集、上下文保持、流程切换/恢复/取消、意图澄清、闲聊兜底，
并产出可观测的处理轨迹（trace）。
"""
from __future__ import annotations

import time
import uuid
from typing import Any

from . import actions, flows, intents, products, slots as S, store
from .schema import BotMessageOut, ChatObject, ChatObjectAttribute


# ---------------------------------------------------------------- 结果结构

class TurnResult:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.trace: dict[str, Any] = {
            "steps": [],
            "intent": None,
            "slots": {},
            "action": None,
        }
        self.new_state: dict[str, Any] | None = None
        self.intent: str | None = None

    def bot(self, text: str, *, intent: str | None = None,
            obj: ChatObject | None = None, suggestions: list[str] | None = None,
            quick_replies: list[dict[str, Any]] | None = None) -> None:
        self.messages.append({
            "text": text, "intent": intent,
            "object": obj.model_dump(exclude_none=True) if obj else None,
            "suggestions": suggestions,
            "quickReplies": quick_replies,
        })


def _ts() -> float:
    return time.time()


def _step(result: TurnResult, name: str, **extra: Any) -> None:
    result.trace["steps"].append({"step": name, "ts": _ts(), **extra})


# ---------------------------------------------------------------- 状态操作

def _new_task(flow: flows.FlowDef) -> dict[str, Any]:
    return {
        "flow_id": flow.flow_id,
        "label": flow.label,
        "slots": {},
        "phase": "collect",  # collect / confirm / done
        "started_at": _ts(),
    }


def _interrupt(state: dict[str, Any]) -> None:
    """暂存当前任务并清空，准备切换到新任务。"""
    if state.get("active_task"):
        state.setdefault("interrupted_tasks", []).append(state["active_task"])
        state["active_task"] = None


def _resume(state: dict[str, Any]) -> bool:
    """从暂存栈恢复最近一个任务。"""
    stack = state.get("interrupted_tasks") or []
    if not stack:
        return False
    state["active_task"] = stack.pop()
    state["interrupted_tasks"] = stack
    state["active_task"]["phase"] = "collect"
    return True


def _cancel_active(state: dict[str, Any]) -> None:
    state["active_task"] = None


# ---------------------------------------------------------------- 业务对象

def _extract_from_object(obj: dict[str, Any] | None) -> dict[str, Any]:
    """从旅客发送的业务对象消息中抽取槽位。"""
    if not obj:
        return {}
    out: dict[str, Any] = {}
    otype = obj.get("type")
    attrs = {a.get("label"): a.get("value") for a in (obj.get("attributes") or [])}
    if otype == "order":
        no = obj.get("id") or obj.get("title") or attrs.get("订单号")
        if no:
            out["order_no"] = str(no)
    return out


_POLICY_HINTS = (
    "多久到账", "到账", "规则", "政策", "退改", "手续费", "怎么退", "怎么改",
    "怎么预订", "如何预订", "如何退款", "退款规则", "退票规则", "退订规则",
    "改签", "证件", "联系电话", "联系方式", "需要带", "出行须知", "预订规则",
)


def _looks_like_policy_question(text: str) -> bool:
    t = (text or "")
    if any(h in t for h in _POLICY_HINTS):
        return True
    # 疑问句式 + 政策词
    if ("吗" in t or "？" in t or "?" in t) and any(
        k in t for k in ("退", "改签", "预订", "证件", "规则", "到账")
    ):
        return True
    return False


def _looks_structured(text: str) -> bool:
    """输入是否像结构化值（订单号/车次号/日期等），而非自然语言描述。"""
    t = (text or "").strip()
    if S.extract_order_no(t) or S.extract_train_no(t) or S.extract_flight_no(t):
        return True
    if S.extract_date(t) and len(t) <= 12:
        return True
    return False


# 纯结构化回答词（用于区分”回答上一个槽位”与”提供自由描述”）
_PURE_OPTION_WORDS = {
    "全额退款", "部分退款", "全额", "部分", "售后", "投诉", "退款", "咨询",
    "确认", "取消", "是", "否",
}


def _is_pure_structured_answer(text: str) -> bool:
    """判断文本是否仅是某个结构化槽位的简短回答（订单号/选项词/短日期）。"""
    t = (text or "").strip()
    if not t:
        return False
    if S.extract_order_no(t) and len(t) <= 24:
        return True
    if t in _PURE_OPTION_WORDS:
        return True
    # 短日期
    if S.extract_date(t) and len(t) <= 12:
        return True
    return False


# ---------------------------------------------------------------- 主流程

def process_turn(
    session: dict[str, Any],
    text: str,
    obj: dict[str, Any] | None,
) -> TurnResult:
    user_id = int(session["user_id"])
    state: dict[str, Any] = session.get("state") or {
        "session_id": session["session_id"],
        "user_id": user_id,
        "active_task": None,
        "interrupted_tasks": [],
        "last_intent": None,
    }
    session_id = session["session_id"]
    result = TurnResult()
    t0 = _ts()
    text = (text or "").strip()

    extracted = S.extract_all(text)
    extracted.update(_extract_from_object(obj))
    result.trace["slots_extracted"] = extracted

    # 1) 取消 / 否定
    if S.is_cancel_command(text):
        _step(result, "cancel_command")
        active = state.get("active_task")
        if active:
            label = active.get("label", "当前任务")
            _cancel_active(state)
            result.bot(f"已取消「{label}」。", intent="cancel_task")
            if _resume(state):
                resumed = state["active_task"]
                flow = flows.get_flow(resumed["flow_id"])
                if flow:
                    nxt = flow.next_missing_slot(resumed["slots"])
                    if nxt:
                        result.bot(f"继续处理「{flow.label}」。{nxt.prompt}")
                    else:
                        result.bot(f"继续处理「{flow.label}」。")
            result.intent = "cancel_task"
            result.trace["intent"] = "cancel_task"
            result.new_state = state
            return _finish(result, state, t0)
        else:
            result.bot("当前没有进行中的任务。有什么可以帮您的吗？",
                       suggestions=["查询订单", "三亚五星级酒店", "我要退款"])
            result.intent = "cancel_task"
            result.new_state = state
            return _finish(result, state, t0)

    # 2) 意图识别
    best_intent, best_score, candidates = intents.classify(text)
    _step(result, "intent_recognition",
          intent=best_intent, score=best_score, candidates=candidates)
    result.trace["intent"] = best_intent

    # 2.5) 政策/规则类提问（退款多久到账、退改政策等）→ 优先 FAQ，而非进入退款任务
    if _looks_like_policy_question(text):
        best_intent = "faq"
        _step(result, "policy_redirect")

    # 3) 当前存在进行中的任务 → 优先在任务上下文里处理
    active = state.get("active_task")
    if active:
        flow = flows.get_flow(active["flow_id"])

        # 3a) 确认阶段
        if active.get("phase") == "confirm":
            if S.is_yes(text):
                _step(result, "action_confirm_yes")
                filled = active["slots"]
                action_res = flows.execute_action(flow, filled, user_id, session_id)
                _step(result, "action_executed", ok=True)
                result.trace["action"] = flow.flow_id
                result.bot(action_res.get("text", "已处理"), intent=active["flow_id"],
                           obj=_to_obj(action_res.get("object")))
                _cancel_active(state)
                _maybe_resume(result, state)
                result.intent = active["flow_id"]
                result.new_state = state
                return _finish(result, state, t0)
            if S.is_no(text):
                _cancel_active(state)
                result.bot("已取消本次操作。", intent=active["flow_id"])
                _maybe_resume(result, state)
                result.intent = active["flow_id"]
                result.new_state = state
                return _finish(result, state, t0)

        # 3b) 是否触发了不同的强任务意图 → 流程切换（暂存当前）
        switched = _maybe_switch_task(result, state, active, best_intent, candidates, text, extracted)
        if switched:
            result.new_state = state
            return _finish(result, state, t0)

        # 3c) 在当前任务里收集槽位
        if flow:
            return _continue_task(result, state, active, flow, text, extracted, user_id, session_id, t0)

    # 4) 意图澄清（多个意图并列高分）
    if intents.needs_clarification(best_intent, best_score, candidates):
        _step(result, "clarify")
        top = candidates[:3]
        labels = [intents.intent_label(it) for it, _ in top]
        result.intent = "clarify"
        result.trace["intent"] = "clarify"
        result.bot(
            "我不太确定您的需求，您是想：\n" + "\n".join(f"· {lb}" for lb in labels) + "\n请告诉我具体一些。",
            intent="clarify",
            suggestions=[intents.intent_label(it) for it, _ in top],
        )
        result.new_state = state
        return _finish(result, state, t0)

    # 5) 无任务上下文：按意图分派
    if best_intent is None:
        return _chitchat(result, state, text, t0)

    if intents.is_task_intent(best_intent):
        flow = flows.get_flow_by_intent(best_intent)
        if flow:
            result.bot(flow.intro, intent=best_intent)
            # 用本轮抽取的槽位预填
            _start_task(state, flow, extracted)
            return _continue_task(result, state, state["active_task"], flow, text, extracted, user_id, session_id, t0)

    # 4.5) 业务对象消息自动驱动查询：发送订单对象 → 订单查询
    if not state.get("active_task") and extracted.get("order_no") and (
        obj or any(k in text for k in ("查", "看一下", "看看", "这个订单", "详情", "订单"))
    ):
        order_no = extracted["order_no"]
        _step(result, "object_order_query")
        res = actions.query_order(order_no, user_id)
        result.trace["action"] = "query_order"
        result.bot(res.get("text", "已查询"), intent="query_order", obj=_to_obj(res.get("object")))
        result.intent = "query_order"
        result.new_state = state
        return _finish(result, state, t0)

    if intents.is_consult_intent(best_intent):
        _step(result, "consult", intent=best_intent)
        res = products.handle_consult(best_intent, text, extracted)
        result.trace["action"] = best_intent
        result.bot(res.get("text", "暂无相关信息"), intent=best_intent,
                   obj=_to_obj(res.get("object")))
        result.intent = best_intent
        result.new_state = state
        return _finish(result, state, t0)

    if best_intent == "faq":
        _step(result, "faq_search")
        faqs = store.search_faq(text)
        if faqs:
            answer = faqs[0]["answer"]
            items = [ChatObject(type="faq", title=f["question"],
                                attributes=[ChatObjectAttribute(label="答案", value=f["answer"])])
                     for f in faqs]
            obj = ChatObject(type="list", title="相关知识", items=items)
            result.bot(answer, intent="faq", obj=obj,
                       suggestions=[f["question"] for f in faqs[1:]])
        else:
            result.bot("暂未找到相关规则，您可以换个说法，或描述具体订单/产品我来帮您查。", intent="faq")
        result.intent = "faq"
        result.new_state = state
        return _finish(result, state, t0)

    if best_intent == "help":
        return _help(result, state, t0)

    return _chitchat(result, state, text, t0)


# ---------------------------------------------------------------- 任务收集中

def _continue_task(result: TurnResult, state: dict[str, Any], task: dict[str, Any],
                   flow: flows.FlowDef, text: str, extracted: dict[str, Any],
                   user_id: int, session_id: str, t0: float) -> TurnResult:
    slots = task.setdefault("slots", {})
    # 合并本轮抽取的槽位（按 flow 需要的槽位名）
    for slot in flow.slots:
        if slot.name in extracted and not slots.get(slot.name):
            slots[slot.name] = extracted[slot.name]
    # 若本轮有文本且当前在收集，尝试用当前缺槽位的 extract
    missing = flow.next_missing_slot(slots)
    if missing and text:
        # 自由文本槽位（原因/描述）：仅当本轮文本不是”纯结构化回答”（如”全额退款”属于退款类型）
        # 时才填充，避免把结构化回复误塞进描述槽位；但首条消息里包含完整描述时应被采纳。
        is_free_text_slot = missing.name in ("reason", "description")
        free_text_ok = True
        if is_free_text_slot:
            free_text_ok = not _is_pure_structured_answer(text)
        value = None
        if not is_free_text_slot or free_text_ok:
            value, _err = flows.fill_slot(missing, text)
        if value not in (None, ""):
            slots[missing.name] = value
            result.trace.setdefault("slots_collected", {})[missing.name] = value
            _step(result, "slot_filled", slot=missing.name)

    # 仍缺槽位 → 追问
    missing = flow.next_missing_slot(slots)
    if missing:
        quick = None
        if missing.options:
            quick = [{"label": lbl, "value": val} for lbl, val in missing.options]
        result.trace["slots"] = {k: v for k, v in slots.items()}
        result.bot(missing.prompt, intent=flow.intent, quick_replies=quick,
                   suggestions=None)
        task["phase"] = "collect"
        result.intent = flow.intent
        result.trace["action"] = None
        result.new_state = state
        return _finish(result, state, t0)

    # 槽位齐了
    if flow.confirm_before_action and task.get("phase") != "confirm":
        task["phase"] = "confirm"
        summary = _summarize(flow, slots)
        result.bot(summary + "\n" + flow.confirm_prompt, intent=flow.intent,
                   quick_replies=[{"label": "确认", "value": "确认"},
                                  {"label": "取消", "value": "取消"}])
        result.trace["slots"] = slots
        result.intent = flow.intent
        result.new_state = state
        return _finish(result, state, t0)

    # 直接执行
    action_res = flows.execute_action(flow, slots, user_id, session_id)
    _step(result, "action_executed", flow=flow.flow_id)
    result.trace["action"] = flow.flow_id
    result.trace["slots"] = slots
    result.bot(action_res.get("text", "已处理"), intent=flow.intent,
               obj=_to_obj(action_res.get("object")))
    if flow.success_extra:
        result.messages[-1]["text"] += "\n" + flow.success_extra
    _cancel_active(state)
    _maybe_resume(result, state)
    result.intent = flow.intent
    result.new_state = state
    return _finish(result, state, t0)


def _maybe_switch_task(result: TurnResult, state: dict[str, Any],
                       active: dict[str, Any], best_intent: str | None,
                       candidates: list[tuple[str, float]], text: str,
                       extracted: dict[str, Any]) -> bool:
    """若用户发起了明确的「新」强任务意图，则暂存当前任务并切换。"""
    if best_intent not in intents.TASK_INTENTS:
        return False
    if best_intent == active.get("flow_id"):
        return False  # 同一任务，正常继续
    new_flow = flows.get_flow_by_intent(best_intent)
    if not new_flow:
        return False
    # 仅当命中强度较高（≥1.0）才判定为切换，避免误切
    score = dict(candidates).get(best_intent, 0)
    if score < 1.0:
        return False
    _interrupt(state)
    _step(result, "flow_switch", from_flow=active.get("flow_id"), to_flow=best_intent)
    result.bot(f"已为您切换到「{new_flow.label}」，原「{active.get('label')}」已暂存，稍后会继续。")
    result.bot(new_flow.intro, intent=best_intent)
    _start_task(state, new_flow, extracted)
    # 继续收集
    _continue_task(result, state, state["active_task"], new_flow, text, extracted,
                   int(state["user_id"]), state["session_id"], _ts())
    result.intent = best_intent
    return True


def _maybe_resume(result: TurnResult, state: dict[str, Any]) -> None:
    if _resume(state):
        resumed = state["active_task"]
        flow = flows.get_flow(resumed["flow_id"])
        if flow:
            nxt = flow.next_missing_slot(resumed["slots"])
            if nxt:
                result.bot(f"接着为您处理「{flow.label}」。{nxt.prompt}", intent=flow.intent)
            else:
                result.bot(f"接着为您处理「{flow.label}」。", intent=flow.intent)
            _step(result, "flow_resume", flow=flow.flow_id)


def _start_task(state: dict[str, Any], flow: flows.FlowDef, extracted: dict[str, Any]) -> None:
    task = _new_task(flow)
    for slot in flow.slots:
        if slot.name in extracted:
            task["slots"][slot.name] = extracted[slot.name]
    state["active_task"] = task
    state["last_intent"] = flow.intent


def _summarize(flow: flows.FlowDef, slots: dict[str, Any]) -> str:
    lines = [f"请确认以下{flow.label}信息："]
    for s in flow.slots:
        v = slots.get(s.name)
        if v:
            lines.append(f"· {s.label}：{v}")
    return "\n".join(lines)


# ---------------------------------------------------------------- 兜底

def _chitchat(result: TurnResult, state: dict[str, Any], text: str, t0: float) -> TurnResult:
    _step(result, "chitchat")
    greetings = [
        "您好，我是您的出行智能客服 🧳，可以帮您：查订单、查出行、查酒店/机票/火车票、办理退款、提交工单。",
        "我在的～您可以问我”查询订单 ORD...””三亚五星级酒店””我要退款”等。",
        "没问题，我可以处理酒店、景区、机票、火车票、接送等产品咨询，也能查询订单和办理售后。请问需要什么帮助？",
    ]
    idx = len((state.get("interrupted_tasks") or [])) % len(greetings)
    result.bot(greetings[idx], intent="chitchat",
               suggestions=["查询订单", "三亚有哪些五星级酒店？", "G1 高铁什么时候出发？", "我要退款"])
    result.intent = "chitchat"
    result.trace["intent"] = "chitchat"
    result.new_state = state
    return _finish(result, state, t0)


def _help(result: TurnResult, state: dict[str, Any], t0: float) -> TurnResult:
    _step(result, "help")
    result.bot(
        "我可以帮您完成以下事项：\n"
        "· 产品咨询：酒店、景区、机票、火车票、汽车票、接送服务\n"
        "· 订单查询：提供订单号查询状态/支付/产品\n"
        "· 出行信息查询：查询某订单的入住/出发/行程安排\n"
        "· 退款申请：多轮引导收集订单号、原因并提交\n"
        "· 工单提交：售后/投诉/退款工单，由人工跟进\n"
        "您可以随时回复”取消”退出当前流程。",
        intent="help",
        suggestions=["查询订单", "三亚五星级酒店", "我要退款", "我要投诉"],
    )
    result.intent = "help"
    result.trace["intent"] = "help"
    result.new_state = state
    return _finish(result, state, t0)


# ---------------------------------------------------------------- 辅助

def _to_obj(obj: Any) -> ChatObject | None:
    if not obj:
        return None
    # 已经是 ChatObject，直接返回
    if isinstance(obj, ChatObject):
        return obj
    # 字典形式：重建为 ChatObject
    attrs = [ChatObjectAttribute(**a) for a in (obj.get("attributes") or [])]
    items = None
    if obj.get("items"):
        items = [_to_obj(i) for i in obj["items"] if i]
        items = [i for i in items if i]
    return ChatObject(
        id=obj.get("id"), type=obj.get("type", "product"),
        title=obj.get("title"), subtitle=obj.get("subtitle"),
        attributes=attrs or None, items=items,
    )


def _finish(result: TurnResult, state: dict[str, Any], t0: float) -> TurnResult:
    result.trace["duration_ms"] = int((_ts() - t0) * 1000)
    state["last_intent"] = result.intent
    result.new_state = state
    return result
