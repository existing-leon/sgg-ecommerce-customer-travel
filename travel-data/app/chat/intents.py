"""意图识别：基于关键词组的规则分类器（可配置、可扩展）。

每个意图定义若干关键词组与权重，对文本命中情况打分。设计目标：
- 新增知识意图只需在 :data:`INTENT_RULES` 增配一条，无需改核心代码（非功能-可扩展性）。
- 多意图并列高分时进入澄清流程（需求-意图澄清）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import slots as S


@dataclass
class IntentRule:
    """意图规则。keywords 中任一命中即得分，命中越多分越高。"""

    intent: str
    label: str
    keywords: list[str]
    weight: float = 1.0
    # 互斥的强意图：命中即判定为该意图（用于"我要退款"等明确任务）
    exclusive: bool = False
    # 该意图的槽位预抽取函数名（在 actions/slots 里）
    slot_keys: list[str] = field(default_factory=list)


# 任务型意图
TASK_INTENTS = {"query_order", "query_travel", "apply_refund", "submit_workorder"}
# 信息检索意图（单轮回答，产品咨询）
INFO_INTENTS = {
    "consult_hotel",
    "consult_scenic",
    "consult_flight",
    "consult_train",
    "consult_bus",
    "consult_transfer",
}
# 系统意图
SYSTEM_INTENTS = {"cancel_task", "help", "switch_human"}

INTENT_RULES: list[IntentRule] = [
    IntentRule("query_order", "订单查询",
               ["查订单", "查下订单", "查询订单", "订单查询", "订单状态", "订单怎么样", "订单情况",
                "我的订单", "订单号", "订单详情", "看一下订单", "查我的订单", "帮我查", "查一下"],
               weight=1.0, exclusive=False, slot_keys=["order_no"]),
    IntentRule("query_travel", "出行信息查询",
               ["出行安排", "行程", "出行", "出游", "出游信息", "哪天入住", "入住", "退房",
                "什么时候出发", "出发时间", "航班时间", "下周", "出行计划"],
               weight=1.0, slot_keys=["order_no", "date"]),
    IntentRule("apply_refund", "退款申请",
               ["我要退款", "申请退款", "退款申请", "办理退款", "帮我退款", "退订", "退票",
                "退钱", "我要退", "取消订单退款", "我要退订"],
               weight=1.4, exclusive=True, slot_keys=["order_no", "refund_type"]),
    IntentRule("submit_workorder", "工单提交",
               ["投诉", "我要投诉", "我要反馈", "工单", "转人工", "人工客服", "联系客服",
                "售后", "我要反馈问题", "报修"],
               weight=1.4, exclusive=True, slot_keys=["ticket_type"]),
    IntentRule("consult_hotel", "酒店咨询",
               ["酒店", "住宿", "房型", "入住", "度假酒店", "民宿", "房价", "星级", "大床房",
                "双床房", "套房", "标间"],
               weight=1.0, slot_keys=["cities", "star_rating"]),
    IntentRule("consult_scenic", "景区咨询",
               ["景区", "景点", "门票", "公园", "博物馆", "古镇", "遗址", "乐园", "动物园",
                "植物园", "5a", "4a", "3a", "游玩"],
               weight=1.0, slot_keys=["cities"]),
    IntentRule("consult_flight", "机票咨询",
               ["机票", "航班", "飞机", "航班号", "经济舱", "商务舱", "头等舱", "航班时刻"],
               weight=1.0, slot_keys=["flight_no", "cities"]),
    IntentRule("consult_train", "火车票咨询",
               ["高铁", "动车", "火车票", "火车", "车次", "列车", "二等座", "一等座", "商务座",
                "什么时候出发"],
               weight=1.0, slot_keys=["train_no", "cities"]),
    IntentRule("consult_bus", "汽车票咨询",
               ["汽车票", "大巴", "班车", "客运", "汽车", "班车时刻"],
               weight=1.0, slot_keys=["cities"]),
    IntentRule("consult_transfer", "接送服务咨询",
               ["接送", "接机", "送机", "包车", "专车", "接送站", "机场接送"],
               weight=1.0, slot_keys=["cities"]),
    IntentRule("faq", "FAQ/政策咨询",
               ["规则", "政策", "退款规则", "退改", "退款政策", "预订规则", "出行须知",
                "退票规则", "到账", "手续费", "改签", "怎么退", "怎么改", "证件", "联系电话",
                "怎么预订"],
               weight=0.8),
    IntentRule("cancel_task", "取消任务",
               ["取消", "算了", "不要了", "不办了", "退出", "结束任务"],
               weight=1.5, exclusive=True),
    IntentRule("help", "帮助",
               ["帮助", "你能做什么", "可以做什么", "功能", "菜单", "有哪些服务", "你能帮我"],
               weight=0.6),
]


def classify(text: str) -> tuple[str | None, float, list[tuple[str, float]]]:
    """返回 (最佳意图, 得分, 全部候选 [(意图,得分)])。

    得分 = 命中关键词个数 × 权重。None 表示无任何命中（落入闲聊兜底）。
    """
    if not text:
        return None, 0.0, []
    scored: list[tuple[str, float]] = []
    for rule in INTENT_RULES:
        hits = sum(1 for kw in rule.keywords if kw in text)
        if hits > 0:
            scored.append((rule.intent, hits * rule.weight, rule.exclusive))
    if not scored:
        return None, 0.0, []
    scored.sort(key=lambda x: x[1], reverse=True)
    candidates = [(it, sc) for it, sc, _ in scored]
    best_intent, best_score, exclusive = scored[0]
    if exclusive:
        return best_intent, best_score, candidates
    # 判断是否有并列高分（前两名分差很小）→ 调用方决定是否澄清
    return best_intent, best_score, candidates


def needs_clarification(best_intent: str | None, best_score: float,
                        candidates: list[tuple[str, float]]) -> bool:
    """多个意图得分接近（差距 ≤ 0.5 且都较高）时需要澄清。"""
    if best_intent is None or len(candidates) < 2:
        return False
    if best_score < 1.0:
        return False
    second = candidates[1][1]
    return (best_score - second) <= 0.5 and second >= 1.0


def is_consult_intent(intent: str) -> bool:
    return intent in INFO_INTENTS


def is_task_intent(intent: str) -> bool:
    return intent in TASK_INTENTS


def intent_label(intent: str | None) -> str:
    for rule in INTENT_RULES:
        if rule.intent == intent:
            return rule.label
    if intent == "chitchat":
        return "闲聊"
    if intent == "clarify":
        return "意图澄清"
    return intent or "未知"


def slot_keys_for(intent: str) -> list[str]:
    for rule in INTENT_RULES:
        if rule.intent == intent:
            return rule.slot_keys
    return []
