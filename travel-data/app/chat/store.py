"""智能客服会话 / 消息 / 工单 / FAQ 的持久化与建表。

为避免依赖手动执行 SQL，应用启动时调用 :func:`ensure_chat_tables` 幂等建表，
并写入 FAQ 种子数据。这里刻意对 chat 相关表不加外键约束，保证对外部业务表
的依赖失败时（如 orders 数据异常）客服会话层仍可降级可用（非功能-可靠性）。
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from ..database import db_cursor, fetch_all, fetch_one, execute
from ..utils import local_now

# 建表 DDL（IF NOT EXISTS，幂等），与 sql/travel.sql 末尾保持一致。
_CHAT_DDL = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    session_id VARCHAR(40) NOT NULL,
    user_id BIGINT UNSIGNED NOT NULL,
    title VARCHAR(200) NULL,
    state JSON NULL,
    message_count INT NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    closed_at DATETIME NULL,
    UNIQUE KEY uk_chat_sessions_sid (session_id),
    KEY idx_chat_sessions_user (user_id, updated_at)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;
CREATE TABLE IF NOT EXISTS chat_messages (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    session_id VARCHAR(40) NOT NULL,
    user_id BIGINT UNSIGNED NOT NULL,
    message_id VARCHAR(40) NOT NULL,
    role VARCHAR(10) NOT NULL,
    text TEXT NULL,
    payload JSON NULL,
    intent VARCHAR(40) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY idx_chat_messages_session (session_id, id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;
CREATE TABLE IF NOT EXISTS chat_traces (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    session_id VARCHAR(40) NOT NULL,
    user_id BIGINT UNSIGNED NOT NULL,
    message_id VARCHAR(40) NOT NULL,
    trace JSON NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY idx_chat_traces_session (session_id, id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;
CREATE TABLE IF NOT EXISTS work_orders (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    ticket_no VARCHAR(50) NOT NULL,
    user_id BIGINT UNSIGNED NOT NULL,
    session_id VARCHAR(40) NULL,
    ticket_type_code VARCHAR(20) NOT NULL,
    order_id BIGINT UNSIGNED NULL,
    order_no VARCHAR(50) NULL,
    description TEXT NOT NULL,
    status_code VARCHAR(20) NOT NULL DEFAULT 'open',
    priority_code VARCHAR(20) NOT NULL DEFAULT 'normal',
    expected_hours INT NOT NULL DEFAULT 24,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_work_orders_no (ticket_no),
    KEY idx_work_orders_user (user_id, status_code)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;
CREATE TABLE IF NOT EXISTS kb_faq_items (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    category_code VARCHAR(40) NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    keywords TEXT NULL,
    sort_order INT NOT NULL DEFAULT 0,
    status_code VARCHAR(20) NOT NULL DEFAULT 'active',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    KEY idx_kb_faq_category (category_code, sort_order)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;
"""

# FAQ 种子数据：(category, question, answer, keywords, sort_order)
_FAQ_SEED: list[tuple[str, str, str, str, int]] = [
    (
        "policy_refund",
        "订单退款规则是什么？",
        "已支付订单可按订单明细申请退款：未出行/未入住一般全额退款；部分产品（特价机票、"
        "节假日酒店）可能产生手续费，以订单详情中的退改政策为准。退款审核通过后，原路退回 "
        "1-7 个工作日到账。",
        "退款 退票 退订 退 怎么退 退款规则 手续费",
        1,
    ),
    (
        "policy_refund",
        "退款多久到账？",
        "退款申请审核通过后，款项将原路退回至支付账户，一般 1-7 个工作日到账，"
        "具体到账时间以支付渠道为准。",
        "退款到账 多久 原路 工作日",
        2,
    ),
    (
        "policy_booking",
        "酒店预订规则是怎样的？",
        "酒店按入住到退房的间夜计价，订单需选择入住日期与离店日期。预订后通常保留到当日 "
        "最晚到店时间（各酒店不同，详见酒店详情），超时未到可能被取消。同一订单可预订的间数"
        "受酒店最大房量限制。",
        "酒店 预订 入住 退房 规则 保留 间夜",
        3,
    ),
    (
        "policy_booking",
        "门票/机票如何预订？",
        "景点门票按游玩日期出票；机票、火车票、汽车票需选择具体班次和出行日期，并填写出行人。"
        "出行人信息须与证件一致，建议提前在“常用出行人”中维护。",
        "门票 机票 火车票 汽车票 预订 出行人",
        4,
    ),
    (
        "policy_travel",
        "出行需要带什么证件？",
        "请携带与订单出行人一致的证件：国内航班/火车需身份证，国际航班需护照，"
        "景区凭电子票或身份证入园。建议出行前在订单详情核对出行人信息。",
        "证件 身份证 护照 出行 入园",
        5,
    ),
    (
        "policy_travel",
        "如何改签或退票？",
        "未出行的交通票（机票/火车票/汽车票）可在订单详情中申请改签或退款，"
        "是否符合及手续费以产品退改政策为准。如需帮助可直接告诉我订单号。",
        "改签 改 退票 改期 退",
        6,
    ),
    (
        "platform",
        "你们提供哪些产品？",
        "我们提供酒店、景点门票、机票、火车票、汽车票、接送服务（接机/送机/包车）等一站式出行产品，"
        "覆盖搜索、下单、支付、出行和售后全流程。",
        "产品 服务 有哪些 酒店 机票 景点 接送",
        7,
    ),
    (
        "platform",
        "如何联系人工客服？",
        "您可以直接描述遇到的问题，我能帮您查询订单、办理退款或提交工单。如问题复杂，"
        "回复“转人工”或“我要投诉”，我会为您创建工单，由客服人员跟进。",
        "人工 客服 联系 电话 转人工",
        8,
    ),
]


def ensure_chat_tables() -> None:
    """幂等建表 + 写入 FAQ 种子数据，供应用启动调用。"""
    with db_cursor() as (_, cursor):
        for stmt in _CHAT_DDL.strip().split("CREATE TABLE IF NOT EXISTS"):
            stmt = stmt.strip()
            if not stmt:
                continue
            cursor.execute("CREATE TABLE IF NOT EXISTS " + stmt)
        # 种子 FAQ：仅当表为空时写入，保证幂等。
        cursor.execute("SELECT COUNT(*) AS c FROM kb_faq_items")
        count = int(cursor.fetchone()["c"])
        if count == 0:
            cursor.executemany(
                """
                INSERT INTO kb_faq_items
                    (category_code, question, answer, keywords, sort_order, status_code)
                VALUES (%s, %s, %s, %s, %s, 'active')
                """,
                _FAQ_SEED,
            )


# ---------------------------------------------------------------- 会话

def new_session_id() -> str:
    return uuid.uuid4().hex


def create_session(user_id: int, title: str | None = None) -> dict[str, Any]:
    session_id = new_session_id()
    state = {
        "session_id": session_id,
        "user_id": user_id,
        "active_task": None,
        "interrupted_tasks": [],
        "last_intent": None,
    }
    with db_cursor() as (_, cursor):
        cursor.execute(
            """
            INSERT INTO chat_sessions (session_id, user_id, title, state, message_count)
            VALUES (%s, %s, %s, %s, 0)
            """,
            (session_id, user_id, title or "新会话", json.dumps(state, ensure_ascii=False)),
        )
    return load_session(session_id)  # type: ignore[return-value]


def load_session(session_id: str) -> dict[str, Any] | None:
    row = fetch_one(
        "SELECT * FROM chat_sessions WHERE session_id = %s", (session_id,)
    )
    if row is None:
        return None
    state = row["state"]
    if isinstance(state, str):
        state = json.loads(state) if state else None
    row["state"] = state or {
        "session_id": session_id,
        "user_id": int(row["user_id"]),
        "active_task": None,
        "interrupted_tasks": [],
        "last_intent": None,
    }
    row["user_id"] = int(row["user_id"])
    return row


def save_session(session_id: str, state: dict[str, Any], title: str | None = None) -> None:
    with db_cursor() as (_, cursor):
        if title:
            cursor.execute(
                """
                UPDATE chat_sessions
                SET state = %s, title = %s, updated_at = %s
                WHERE session_id = %s
                """,
                (json.dumps(state, ensure_ascii=False), title, local_now(), session_id),
            )
        else:
            cursor.execute(
                "UPDATE chat_sessions SET state = %s, updated_at = %s WHERE session_id = %s",
                (json.dumps(state, ensure_ascii=False), local_now(), session_id),
            )


def list_sessions(user_id: int, limit: int = 50) -> list[dict[str, Any]]:
    rows = fetch_all(
        """
        SELECT session_id, user_id, title, message_count, created_at, updated_at, closed_at
        FROM chat_sessions
        WHERE user_id = %s
        ORDER BY updated_at DESC, id DESC
        LIMIT %s
        """,
        (user_id, limit),
    )
    return rows


# ---------------------------------------------------------------- 消息

def append_message(
    session_id: str,
    user_id: int,
    message_id: str,
    role: str,
    text: str | None,
    payload: dict[str, Any] | None = None,
    intent: str | None = None,
) -> dict[str, Any]:
    payload_json = json.dumps(payload, ensure_ascii=False) if payload else None
    with db_cursor() as (_, cursor):
        cursor.execute(
            """
            INSERT INTO chat_messages
                (session_id, user_id, message_id, role, text, payload, intent)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (session_id, user_id, message_id, role, text, payload_json, intent),
        )
        cursor.execute(
            """
            UPDATE chat_sessions
            SET message_count = message_count + 1, updated_at = %s
            WHERE session_id = %s
            """,
            (local_now(), session_id),
        )
    return {
        "role": role,
        "text": text,
        "payload": payload,
        "intent": intent,
        "messageId": message_id,
    }


def list_messages(session_id: str, limit: int = 200) -> list[dict[str, Any]]:
    rows = fetch_all(
        """
        SELECT id, session_id, message_id, role, text, payload, intent, created_at
        FROM chat_messages
        WHERE session_id = %s
        ORDER BY id ASC
        LIMIT %s
        """,
        (session_id, limit),
    )
    result = []
    for row in rows:
        payload = row["payload"]
        if isinstance(payload, str):
            payload = json.loads(payload) if payload else None
        result.append(
            {
                "messageId": row["message_id"],
                "role": row["role"],
                "text": row["text"],
                "payload": payload,
                "intent": row["intent"],
                "createdAt": row["created_at"].strftime("%Y-%m-%d %H:%M:%S")
                if row["created_at"]
                else None,
            }
        )
    return result


# ---------------------------------------------------------------- 轨迹

def append_trace(
    session_id: str, user_id: int, message_id: str, trace: dict[str, Any]
) -> None:
    with db_cursor() as (_, cursor):
        cursor.execute(
            """
            INSERT INTO chat_traces (session_id, user_id, message_id, trace)
            VALUES (%s, %s, %s, %s)
            """,
            (session_id, user_id, message_id, json.dumps(trace, ensure_ascii=False)),
        )


def list_traces(session_id: str, limit: int = 50) -> list[dict[str, Any]]:
    rows = fetch_all(
        """
        SELECT message_id, trace, created_at
        FROM chat_traces
        WHERE session_id = %s
        ORDER BY id DESC
        LIMIT %s
        """,
        (session_id, limit),
    )
    out = []
    for row in rows:
        trace = row["trace"]
        if isinstance(trace, str):
            trace = json.loads(trace) if trace else None
        out.append(
            {
                "messageId": row["message_id"],
                "trace": trace,
                "createdAt": row["created_at"].strftime("%Y-%m-%d %H:%M:%S")
                if row["created_at"]
                else None,
            }
        )
    return out


# ---------------------------------------------------------------- 工单

def create_work_order(
    user_id: int,
    ticket_type_code: str,
    description: str,
    order_id: int | None = None,
    order_no: str | None = None,
    session_id: str | None = None,
    expected_hours: int = 24,
    ticket_no: str | None = None,
) -> dict[str, Any]:
    ticket_no = ticket_no or f"TK{local_now().strftime('%Y%m%d%H%M%S%f')}"
    with db_cursor() as (_, cursor):
        cursor.execute(
            """
            INSERT INTO work_orders
                (ticket_no, user_id, session_id, ticket_type_code, order_id, order_no,
                 description, status_code, priority_code, expected_hours)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'open', 'normal', %s)
            """,
            (
                ticket_no,
                user_id,
                session_id,
                ticket_type_code,
                order_id,
                order_no,
                description,
                expected_hours,
            ),
        )
        wo_id = cursor.lastrowid
    row = fetch_one("SELECT * FROM work_orders WHERE id = %s", (wo_id,))
    return row  # type: ignore[return-value]


# ---------------------------------------------------------------- FAQ

def search_faq(text: str, limit: int = 3) -> list[dict[str, Any]]:
    """关键词召回 FAQ，按命中关键词数排序。"""
    rows = fetch_all(
        "SELECT id, category_code, question, answer, keywords FROM kb_faq_items WHERE status_code = 'active'"
    )
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, row in enumerate(rows):
        kws = [k.strip() for k in (row["keywords"] or "").split() if k.strip()]
        hits = sum(1 for k in kws if k in text)
        # 题面命中额外加权
        if row["question"] and any(q in text for q in row["question"].replace("？", "").split("/")):
            hits += 1
        if hits > 0:
            scored.append((hits, idx, row))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [
        {
            "faqId": r["id"],
            "category": r["category_code"],
            "question": r["question"],
            "answer": r["answer"],
        }
        for _, _, r in scored[:limit]
    ]


def list_faq() -> list[dict[str, Any]]:
    rows = fetch_all(
        """
        SELECT id, category_code, question, answer
        FROM kb_faq_items
        WHERE status_code = 'active'
        ORDER BY sort_order ASC, id ASC
        """
    )
    return rows
