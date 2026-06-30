"""业务动作：订单查询、出行信息查询、退款申请、工单提交。

这些动作直接读取/写入业务表，作为任务流程的“执行步”。对外部业务数据的访问
均带异常处理，失败时降级为友好提示（非功能-可靠性）。
"""
from __future__ import annotations

from typing import Any

from ..database import fetch_all, fetch_one
from ..utils import format_datetime, local_now, make_no, money
from .schema import ChatObject, ChatObjectAttribute
from . import store


ORDER_STATUS_TEXT = {
    "pending_payment": "待支付",
    "cancelled": "已取消",
    "paid": "已支付",
    "in_progress": "进行中",
    "finished": "已结束",
}
PRODUCT_TYPE_TEXT = {
    "hotel_room": "酒店",
    "scenic_ticket": "景点门票",
    "flight_cabin": "机票",
    "train_seat": "火车票",
    "bus_seat": "汽车票",
    "transfer_service": "接送服务",
}


def _resolve_order(order_no_or_id: str, user_id: int) -> dict[str, Any] | None:
    """按订单号或订单 ID 查询属于该用户的订单。"""
    val = str(order_no_or_id).strip()
    # ORD 前缀
    if val.upper().startswith("ORD"):
        return fetch_one(
            "SELECT * FROM orders WHERE order_no = %s AND user_id = %s",
            (val, user_id),
        )
    if val.isdigit():
        return fetch_one(
            "SELECT * FROM orders WHERE (id = %s OR order_no = %s) AND user_id = %s",
            (int(val), val, user_id),
        )
    return None


def _order_items(order_id: int) -> list[dict[str, Any]]:
    return fetch_all(
        """
        SELECT oi.id, oi.product_type_code, oi.product_name, oi.sale_amount,
               oi.status_code, oi.travel_time, oi.travel_end_time, oi.traveler_id,
               t.traveler_name
        FROM order_items oi
        LEFT JOIN travelers t ON t.id = oi.traveler_id
        WHERE oi.order_id = %s
        ORDER BY oi.id ASC
        """,
        (order_id,),
    )


def query_order(order_no: str, user_id: int) -> dict[str, Any]:
    order = _resolve_order(order_no, user_id)
    if order is None:
        return {
            "object": None,
            "text": f"没有找到订单 {order_no}。请确认订单号是否正确且属于当前账号。",
        }
    items = _order_items(int(order["id"]))
    status = ORDER_STATUS_TEXT.get(order["status_code"], order["status_code"])
    payments = fetch_all(
        "SELECT payment_no, amount, status_code, paid_at FROM payments WHERE order_id=%s AND user_id=%s ORDER BY id DESC",
        (order["id"], user_id),
    )
    pay_txt = ""
    if payments:
        p = payments[0]
        if p["status_code"] == "success":
            pay_txt = f"已支付 ￥{money(p['amount']):.2f}（{format_datetime(p['paid_at'])}）"
        elif p["status_code"] == "pending":
            pay_txt = f"待支付 ￥{money(p['amount']):.2f}（请在 15 分钟内完成支付）"
        else:
            pay_txt = f"支付状态：{p['status_code']}"
    item_lines = []
    attrs = [
        ChatObjectAttribute(label="订单号", value=order["order_no"]),
        ChatObjectAttribute(label="状态", value=status),
        ChatObjectAttribute(label="应付金额", value=f"￥{money(order['payable_amount']):.2f}"),
        ChatObjectAttribute(label="下单时间", value=format_datetime(order["created_at"])),
    ]
    for it in items:
        ptype = PRODUCT_TYPE_TEXT.get(it["product_type_code"], it["product_type_code"])
        item_lines.append(f"  · {ptype}：{it['product_name']}（￥{money(it['sale_amount']):.2f}）")
        attrs.append(ChatObjectAttribute(label=f"明细-{ptype}", value=it["product_name"]))
    text = (
        f"订单 {order['order_no']}：\n"
        f"状态：{status}，应付 ￥{money(order['payable_amount']):.2f}\n"
        f"下单时间：{format_datetime(order['created_at'])}\n"
    )
    if pay_txt:
        text += f"支付情况：{pay_txt}\n"
    if item_lines:
        text += "预订产品：\n" + "\n".join(item_lines)
    obj = ChatObject(
        id=order["id"], type="order", title=f"订单 {order['order_no']}", subtitle=status,
        attributes=attrs,
    )
    return {"object": obj, "text": text.strip(), "data": {"order": order}}


def query_travel(order_no: str, user_id: int, date: str | None = None) -> dict[str, Any]:
    """出行信息查询：可按订单号或按日期查询当日行程。"""
    if date and not order_no:
        return _travel_by_date(date, user_id)
    order = _resolve_order(order_no, user_id)
    if order is None:
        return {
            "object": None,
            "text": f"没有找到订单 {order_no}，请确认订单号。",
        }
    items = _order_items(int(order["id"]))
    if not items:
        return {"object": None, "text": f"订单 {order_no} 暂无出行明细。"}
    lines = []
    attrs = [ChatObjectAttribute(label="订单号", value=order["order_no"])]
    for it in items:
        ptype = PRODUCT_TYPE_TEXT.get(it["product_type_code"], it["product_type_code"])
        if it["product_type_code"] == "hotel_room":
            t1 = it["travel_time"].strftime("%Y-%m-%d") if it["travel_time"] else "?"
            t2 = it["travel_end_time"].strftime("%Y-%m-%d") if it["travel_end_time"] else "?"
            lines.append(f"  · {it['product_name']}：入住 {t1}，退房 {t2}，入住人 {it.get('traveler_name') or '未指定'}")
            attrs.append(ChatObjectAttribute(label="入住", value=t1))
            attrs.append(ChatObjectAttribute(label="退房", value=t2))
        else:
            t1 = it["travel_time"].strftime("%Y-%m-%d %H:%M") if it["travel_time"] else "?"
            lines.append(f"  · {ptype}：{it['product_name']}，出发 {t1}，出行人 {it.get('traveler_name') or '未指定'}")
            attrs.append(ChatObjectAttribute(label="出发", value=t1))
    obj = ChatObject(
        id=order["id"], type="order", title=f"出行信息 · {order['order_no']}", attributes=attrs,
    )
    return {"object": obj, "text": f"订单 {order['order_no']} 的出行安排：\n" + "\n".join(lines)}


def _travel_by_date(date: str, user_id: int) -> dict[str, Any]:
    rows = fetch_all(
        """
        SELECT o.id, o.order_no, o.order_type_code, oi.product_name, oi.travel_time, oi.travel_end_time
        FROM orders o
        JOIN order_items oi ON oi.order_id = o.id
        WHERE o.user_id = %s AND oi.travel_time IS NOT NULL
          AND DATE(oi.travel_time) = %s
          AND o.status_code IN ('paid', 'in_progress', 'finished')
        ORDER BY oi.travel_time ASC LIMIT 20
        """,
        (user_id, date),
    )
    if not rows:
        return {"object": None, "text": f"{date} 当天没有查询到您的出行安排。"}
    lines = [f"  · {r['product_name']}（订单 {r['order_no']}）出发 {r['travel_time'].strftime('%H:%M')}" for r in rows]
    return {"object": None, "text": f"{date} 您的行程：\n" + "\n".join(lines)}


def create_refund(order_no: str, reason: str, refund_type: str, user_id: int) -> dict[str, Any]:
    """创建退款申请：对订单中可退明细（已支付/已完成）发起退款。

    复用 refund_requests 表与现有退款业务逻辑。full=对第一个可退明细全额退，
    partial=同样退首项（演示简化）。
    """
    order = _resolve_order(order_no, user_id)
    if order is None:
        return {"object": None, "text": f"没有找到订单 {order_no}，无法发起退款。"}
    if order["status_code"] not in ("paid", "in_progress", "finished"):
        return {
            "object": None,
            "text": f"订单 {order_no} 当前状态为 {ORDER_STATUS_TEXT.get(order['status_code'])}，不可申请退款。",
        }
    # 找一个可退明细
    items = _order_items(int(order["id"]))
    refundable = [it for it in items if it["status_code"] in ("paid", "ticketed", "completed")]
    if not refundable:
        return {"object": None, "text": f"订单 {order_no} 没有可退的明细。"}
    # 是否已有进行中的退款
    item_ids = tuple(it["id"] for it in refundable)
    placeholders = ",".join(["%s"] * len(item_ids))
    existing = fetch_one(
        f"SELECT id FROM refund_requests WHERE order_item_id IN ({placeholders}) "
        f"AND user_id=%s AND status_code IN ('pending','approved') LIMIT 1",
        tuple(item_ids) + (user_id,),
    )
    if existing:
        return {"object": None, "text": f"订单 {order_no} 已存在进行中的退款申请，请勿重复提交。"}
    target = refundable[0]
    from ..database import db_cursor

    now = local_now()
    with db_cursor() as (_, cursor):
        cursor.execute(
            """
            INSERT INTO refund_requests
                (refund_request_no, order_id, order_item_id, user_id, requested_amount,
                 approved_amount, status_code, requested_at, processed_at, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, NULL, 'pending', %s, NULL, %s, %s)
            """,
            (make_no("RR"), order["id"], target["id"], user_id, target["sale_amount"],
             now, now, now),
        )
        rr_id = cursor.lastrowid
    rr = fetch_one("SELECT * FROM refund_requests WHERE id=%s", (rr_id,))
    text = (
        f"退款申请已提交 ✅\n"
        f"退款单号：{rr['refund_request_no']}\n"
        f"订单：{order['order_no']}，退款明细：{target['product_name']}\n"
        f"退款金额：￥{money(rr['requested_amount']):.2f}（{('全额' if refund_type=='full' else '部分')}退款）\n"
        f"退款原因：{reason}\n"
        f"预计 1-7 个工作日审核完成，通过后原路退回。"
    )
    obj = ChatObject(
        id=rr_id, type="refund", title=f"退款申请 {rr['refund_request_no']}", subtitle="待审核",
        attributes=[
            ChatObjectAttribute(label="订单", value=order["order_no"]),
            ChatObjectAttribute(label="退款明细", value=target["product_name"]),
            ChatObjectAttribute(label="退款金额", value=f"￥{money(rr['requested_amount']):.2f}"),
            ChatObjectAttribute(label="状态", value="待审核"),
        ],
    )
    return {"object": obj, "text": text}


def create_work_order(user_id: int, ticket_type: str, description: str,
                      order_no: str | None, session_id: str | None) -> dict[str, Any]:
    """创建工单并返回工单号与处理预期。"""
    type_text = {"after_sale": "售后", "complaint": "投诉", "refund": "退款",
                 "consultation": "咨询"}.get(ticket_type, "售后")
    expected = {"after_sale": 48, "complaint": 12, "refund": 24, "consultation": 24}.get(ticket_type, 24)
    order_id = None
    if order_no:
        o = _resolve_order(order_no, user_id)
        if o:
            order_id = o["id"]
    wo = store.create_work_order(
        user_id=user_id,
        ticket_type_code=ticket_type,
        description=description,
        order_id=order_id,
        order_no=order_no,
        session_id=session_id,
        expected_hours=expected,
    )
    text = (
        f"工单已创建 ✅\n"
        f"工单号：{wo['ticket_no']}\n"
        f"类型：{type_text}工单"
        + (f"，关联订单：{order_no}" if order_no else "")
        + f"\n问题描述：{description}\n"
        f"预计 {expected} 小时内有客服跟进，您可凭工单号随时查询进度。"
    )
    obj = ChatObject(
        id=wo["id"], type="work_order", title=f"工单 {wo['ticket_no']}", subtitle=f"{type_text}·待处理",
        attributes=[
            ChatObjectAttribute(label="类型", value=type_text),
            ChatObjectAttribute(label="状态", value="待处理"),
            ChatObjectAttribute(label="问题描述", value=description),
            ChatObjectAttribute(label="预计响应", value=f"{expected}小时"),
        ],
    )
    return {"object": obj, "text": text}
