"""端到端验收脚本：覆盖需求说明.md 的全部验收标准。

直接调用对话引擎（不经过 HTTP），避免 shell 编码问题。运行：
    uv run python tests/test_chat_e2e.py
"""
from __future__ import annotations

import json

from app.chat import engine, store


def banner(title: str) -> None:
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def run(session: dict, text: str) -> dict:
    result = engine.process_turn(session, text, None)
    state = result.new_state or {}
    store.save_session(session["session_id"], state)
    for m in result.messages:
        store.append_message(session["session_id"], session["user_id"], "x", "bot", m.get("text"))
    return {"messages": result.messages, "state": state, "trace": result.trace}


def show(resp: dict) -> None:
    for m in resp["messages"]:
        print(f"[BOT] {m.get('text')}")
        if m.get("object"):
            print(f"      ↳ 卡片: {m['object'].get('title')}")
    print(f"  (trace intent={resp['trace'].get('intent')}, action={resp['trace'].get('action')})")


def main() -> None:
    user_id = 1
    store.ensure_chat_tables()

    # 1. 产品咨询：酒店
    banner("1. 产品咨询 · 酒店（三亚五星级）")
    s = store.create_session(user_id, "酒店咨询")
    show(run(s, "三亚有哪些五星级酒店？"))

    # 2. 产品咨询：火车票按车次
    banner("2. 产品咨询 · 火车票（G1 什么时候出发）")
    s = store.create_session(user_id, "火车票咨询")
    show(run(s, "G1 这趟高铁什么时候出发？"))

    # 3. 订单查询（多轮槽位：订单号）
    banner("3. 订单查询 · 多轮槽位收集")
    s = store.create_session(user_id, "订单查询")
    show(run(s, "帮我查下我的订单"))            # 无订单号 → 追问
    show(run(s, "ORD0000000001"))               # 提供订单号 → 查询
    # 同时验证上下文保持：换个问法
    show(run(s, "支付情况呢？"))                 # 已结束任务，会走兜底/新意图

    # 4. 出行信息查询
    banner("4. 出行信息查询")
    s = store.create_session(user_id, "出行查询")
    show(run(s, "我的订单 ORD0000000001 哪天入住？"))

    # 5. 退款申请（完整多轮流程：订单号 → 类型 → 原因 → 确认 → 提交）
    banner("5. 退款申请 · 完整多轮任务流程")
    s = store.create_session(user_id, "退款申请")
    show(run(s, "我要退款"))                    # 进入流程，追问订单号
    show(run(s, "ORD0000000001"))               # 提供订单号 → 追问类型
    show(run(s, "全额退款"))                    # 类型 → 追问原因
    show(run(s, "行程临时取消"))                # 原因 → 确认
    show(run(s, "确认"))                        # 提交

    # 6. 工单提交（售后/投诉/退款）
    banner("6. 工单提交 · 投诉")
    s = store.create_session(user_id, "工单")
    show(run(s, "酒店房间和预订描述不一样，我要投诉"))
    show(run(s, "ORD0000000001"))
    show(run(s, "入住的房间不是海景房，要求更换或补偿"))
    show(run(s, "确认"))

    # 7. 流程切换 / 恢复
    banner("7. 流程切换与恢复")
    s = store.create_session(user_id, "流程切换")
    show(run(s, "我要退款"))                    # 进入退款
    show(run(s, "ORD0000000001"))
    show(run(s, "先帮我查一下这个订单"))        # 触发订单查询（切换），退款被暂存
    show(run(s, "继续"))                        # （示例）继续处理

    # 8. 取消流程
    banner("8. 主动取消流程")
    s = store.create_session(user_id, "取消")
    show(run(s, "我要退款"))
    show(run(s, "取消"))

    # 9. FAQ / 政策咨询
    banner("9. FAQ · 退款政策")
    s = store.create_session(user_id, "FAQ")
    show(run(s, "退款多久到账？"))

    # 10. 闲聊兜底
    banner("10. 闲聊兜底")
    s = store.create_session(user_id, "闲聊")
    show(run(s, "你好呀"))

    # 11. 业务对象消息
    banner("11. 业务对象消息（发送订单对象自动提取槽位）")
    s = store.create_session(user_id, "对象消息")
    obj = {"type": "order", "title": "ORD0000000001"}
    result = engine.process_turn(s, "查一下这个订单", obj)
    print(f"[BOT] {result.messages[0].get('text')}")

    # 12. 可观测性：trace 持久化
    banner("12. 可观测性 · 处理轨迹")
    traces = store.list_traces(s["session_id"])
    print(json.dumps(traces[0]["trace"], ensure_ascii=False, indent=2) if traces else "无轨迹")

    # 13. 会话状态持久化 / 恢复
    banner("13. 会话状态持久化与恢复")
    s2 = store.load_session(s["session_id"])
    print("恢复会话状态:", json.dumps(s2["state"], ensure_ascii=False)[:200])

    # 14. 工单落库
    banner("14. 工单 / 退款落库校验")
    from app.database import fetch_all
    print("work_orders:", len(fetch_all("SELECT * FROM work_orders WHERE user_id=%s", (user_id,))))
    print("refund_requests:", len(fetch_all("SELECT * FROM refund_requests WHERE user_id=%s", (user_id,))))

    print("\n✅ 全部验收场景执行完毕。")


if __name__ == "__main__":
    main()
