"""槽位提取：从自然语言文本中抽取订单号、车次/航班号、日期、城市、原因等关键信息。

采用正则 + 词表的方式，无需外部 LLM，保证可靠性（非功能-可靠性）与准确性。
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from ..utils import LOCAL_TZ, local_now

# 订单号：ORD 后跟数字（演示库为 ORD + 10 位数字，兼容用户口语）
_ORDER_NO_RE = re.compile(r"ORD\s?(\d{4,})", re.IGNORECASE)
# 纯数字订单（用户说"订单 123"），仅在任务上下文里作为补充
_BARE_ORDER_RE = re.compile(r"订单\s*(\d{4,})")

# 车次号 / 航班号：G/D/C/T/K/Z + 数字 或 两字母航司码 + 数字
_TRAIN_NO_RE = re.compile(r"\b([GDCZTKP]\d{1,5})\b", re.IGNORECASE)
_FLIGHT_NO_RE = re.compile(r"\b([A-Z0-9]{2}\d{3,5})\b")

# 绝对日期 YYYY-MM-DD 或 YYYY/M/D 或 X月X日
_ABS_DATE_RE = re.compile(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})")
_CN_DATE_RE = re.compile(r"(\d{1,2})月(\d{1,2})[日号]")

# 相对日期词
_RELATIVE_DAYS = {
    "今天": 0,
    "今日": 0,
    "明天": 1,
    "明日": 1,
    "后天": 2,
    "大后天": 3,
}
_WEEKDAY = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

_WEEKDAY_MAP = {
    "周一": 0,
    "周二": 1,
    "周三": 2,
    "周四": 3,
    "周五": 4,
    "周六": 5,
    "周日": 6,
    "星期一": 0,
    "星期二": 1,
    "星期三": 2,
    "星期四": 3,
    "星期五": 4,
    "星期六": 5,
    "星期日": 6,
    "星期天": 6,
}

# 星级 / 评级词
_STAR_WORDS = {
    "五星级": "5",
    "5星级": "5",
    "五星": "5",
    "四星级": "4",
    "4星级": "4",
    "四星": "4",
    "三星级": "3",
    "3星级": "3",
    "三星": "3",
}

# 退款类型词
_REFUND_TYPE_WORDS = {
    "全额": "full",
    "全部": "full",
    "整单": "full",
    "部分": "partial",
    "单项": "partial",
}

# 工单类型词
_TICKET_TYPE_WORDS = {
    "投诉": "complaint",
    "举报": "complaint",
    "退款": "refund",
    "售后": "after_sale",
    "维修": "after_sale",
    "咨询": "consultation",
    "问题": "after_sale",
    "意见": "complaint",
}

# 常见城市名 → 用于把口语城市解析为 area_id（运行时再查库补全）。保留常用集合即可，
# 其余城市在 actions/products 中按 area_name LIKE 兜底。
COMMON_CITIES: list[str] = [
    "北京", "上海", "广州", "深圳", "杭州", "南京", "成都", "重庆", "西安", "武汉",
    "三亚", "海口", "厦门", "青岛", "大连", "昆明", "丽江", "长沙", "苏州", "天津",
    "哈尔滨", "沈阳", "郑州", "济南", "合肥", "福州", "南昌", "贵阳", "南宁", "兰州",
    "太原", "石家庄", "长春", "银川", "西宁", "拉萨", "乌鲁木齐", "呼和浩特", "珠海", "桂林",
    "张家界", "黄山", "大理", "西双版纳", "九寨沟", "拉萨",
]


def extract_order_no(text: str) -> str | None:
    """提取订单号，返回 ORD 前缀的标准形式。"""
    if not text:
        return None
    m = _ORDER_NO_RE.search(text)
    if m:
        digits = m.group(1)
        # 补齐到 10 位，与演示库 ORD + 10 位对齐（仅当明显是截断时）
        return f"ORD{digits}"
    m = _BARE_ORDER_RE.search(text)
    if m:
        return f"ORD{m.group(1)}"
    return None


def extract_train_no(text: str) -> str | None:
    if not text:
        return None
    # 优先 G/D/C 高铁动车
    for m in _TRAIN_NO_RE.finditer(text):
        val = m.group(1).upper()
        if val[0] in "GDCTKZ":
            return val
    return None


def extract_flight_no(text: str) -> str | None:
    if not text:
        return None
    m = _FLIGHT_NO_RE.search(text)
    if m:
        return m.group(1).upper()
    return None


def extract_star_rating(text: str) -> str | None:
    if not text:
        return None
    for word, code in _STAR_WORDS.items():
        if word in text:
            return code
    return None


def extract_refund_type(text: str) -> str | None:
    if not text:
        return None
    for word, code in _REFUND_TYPE_WORDS.items():
        if word in text:
            return code
    return None


def extract_ticket_type(text: str) -> str | None:
    if not text:
        return None
    for word, code in _TICKET_TYPE_WORDS.items():
        if word in text:
            return code
    return None


def _resolve_relative_date(text: str, today: date) -> date | None:
    # 下/这 周 X
    m = re.search(r"(下|这|这个)?\s*(周|星期)([一二三四五六日天])", text)
    if m:
        prefix = m.group(1) or ""
        day_key = "周" + m.group(3).replace("天", "日")
        if day_key not in _WEEKDAY_MAP:
            day_key = "星期" + m.group(3).replace("天", "日")
        target_wd = _WEEKDAY_MAP.get(day_key)
        if target_wd is not None:
            delta = (target_wd - today.weekday()) % 7
            if prefix == "下":
                delta += 7 if delta == 0 else 7
                if delta <= 7:
                    delta += 7
            if delta == 0:
                delta = 7 if prefix == "下" else 0
            return today + timedelta(days=delta)
    for word, d in _RELATIVE_DAYS.items():
        if word in text:
            return today + timedelta(days=d)
    return None


def extract_date(text: str, now: datetime | None = None) -> str | None:
    """提取日期，返回 YYYY-MM-DD 字符串。"""
    if not text:
        return None
    now = now or local_now()
    today = now.date()
    m = _ABS_DATE_RE.search(text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return date(y, mo, d).strftime("%Y-%m-%d")
        except ValueError:
            pass
    m = _CN_DATE_RE.search(text)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        try:
            return date(today.year, mo, d).strftime("%Y-%m-%d")
        except ValueError:
            pass
    rel = _resolve_relative_date(text, today)
    if rel:
        return rel.strftime("%Y-%m-%d")
    return None


def extract_cities(text: str) -> list[str]:
    """提取文本中出现的城市名（口语形式，不含“市”）。"""
    if not text:
        return []
    hits = []
    for city in COMMON_CITIES:
        if city in text:
            # 去掉重叠子串（如“三亚”在“三亚市”里）
            if not any(city in h and city != h for h in hits):
                hits.append(city)
    return hits


def extract_all(text: str) -> dict[str, Any]:
    """一次性抽取文本中的全部常见槽位，供流程槽位填充复用。"""
    from typing import Any

    result: dict[str, Any] = {}
    order_no = extract_order_no(text)
    if order_no:
        result["order_no"] = order_no
    train_no = extract_train_no(text)
    if train_no:
        result["train_no"] = train_no
    flight_no = extract_flight_no(text)
    if flight_no:
        result["flight_no"] = flight_no
    d = extract_date(text)
    if d:
        result["date"] = d
    star = extract_star_rating(text)
    if star:
        result["star_rating"] = star
    cities = extract_cities(text)
    if cities:
        result["cities"] = cities
    rtype = extract_refund_type(text)
    if rtype:
        result["refund_type"] = rtype
    ttype = extract_ticket_type(text)
    if ttype:
        result["ticket_type"] = ttype
    return result


def is_cancel_command(text: str) -> bool:
    t = (text or "").strip()
    return t in {"取消", "算了", "不要了", "不办了", "退出", "结束", "取消任务", "退出任务"}


def is_yes(text: str) -> bool:
    t = (text or "").strip().lower()
    return t in {"是", "对的", "确认", "好", "好的", "嗯", "没问题", "yes", "y", "ok", "可以"}


def is_no(text: str) -> bool:
    t = (text or "").strip().lower()
    return t in {"否", "不是", "不对", "no", "n", "不要", "不行"}
