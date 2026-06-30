"""产品咨询：信息检索型回答。

直接复用项目既有的业务表（hotels / scenic_spots / flight / train / bus / transfer），
按用户提问检索并组织成自然语言回复 + 结构化对象卡片。结果基于实时业务数据
（非功能-准确性），并对不可用情况降级处理（非功能-可靠性）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from ..database import fetch_all, fetch_one
from ..utils import local_now
from .schema import ChatObject, ChatObjectAttribute
from . import slots as S


def _area_id_by_city(city: str) -> int | None:
    """把城市名解析为 areas.id（优先城市级，否则地区级）。"""
    row = fetch_one(
        """
        SELECT id FROM areas
        WHERE level = 2 AND (area_name = %s OR area_name = %s OR area_full_name LIKE %s)
        AND status_code = 'active'
        ORDER BY level ASC LIMIT 1
        """,
        (city, city + "市", f"%{city}%"),
    )
    return int(row["id"]) if row else None


def _city_name(full_name: Any) -> str:
    """area_full_name 形如 '北京市/市辖区'，取首段更干净。"""
    if not full_name:
        return ""
    return str(full_name).split("/")[0]


def _next_date(days: int = 1) -> str:
    return (local_now().date() + _dt_days(days)).strftime("%Y-%m-%d")


def _dt_days(days: int):
    from datetime import timedelta

    return timedelta(days=days)


def _money(v: Any) -> float | None:
    return float(v) if v is not None else None


def _to_card(title: str, attrs: list[ChatObjectAttribute], type_: str = "product",
             id_: Any = None, subtitle: str | None = None) -> ChatObject:
    return ChatObject(id=id_, type=type_, title=title, subtitle=subtitle, attributes=attrs)


def consult_hotel(text: str, cities: list[str], star: str | None) -> dict[str, Any]:
    """酒店咨询。"""
    area_id = None
    for c in cities:
        area_id = _area_id_by_city(c)
        if area_id:
            break
    # 兜底：从文本直接 LIKE 城市
    if not area_id:
        for c in S.COMMON_CITIES:
            if c in text:
                area_id = _area_id_by_city(c)
                if area_id:
                    break
    check_in = S.extract_date(text) or _next_date(1)
    check_out = _next_date(2)
    if not area_id:
        return {
            "object": None,
            "text": "我可以帮您查询酒店。请问您想去哪个城市？（例如：三亚、上海、杭州）",
        }
    rows = fetch_all(
        """
        SELECT h.id, h.hotel_name, h.star_rating_code, h.hotel_type_code, h.address,
               h.summary, h.check_in_time, h.check_out_time,
               MIN(d.sale_price_amount) AS min_price, MIN(d.currency_code) AS currency
        FROM hotels h
        JOIN hotel_room_types rt ON rt.hotel_id = h.id AND rt.status_code = 'active'
        JOIN hotel_room_daily d ON d.room_type_id = rt.id
        WHERE h.area_id = %s AND h.status_code = 'active'
          AND d.business_date >= %s AND d.business_date < %s
          AND d.status_code = 'active' AND d.available_inventory > 0
        """ + (" AND h.star_rating_code = %s" if star else "") + """
        GROUP BY h.id
        ORDER BY min_price ASC, h.id ASC
        LIMIT 5
        """,
        (area_id, check_in, check_out, star) if star else (area_id, check_in, check_out),
    )
    if not rows:
        return {
            "object": None,
            "text": f"当前{check_in}入住的条件下，该城市暂无可订酒店，换个日期或城市试试？",
        }
    star_txt = {"5": "五星级", "4": "四星级", "3": "三星级"}.get(star, "")
    head = f"为您找到 {len(rows)} 家{star_txt}酒店（{check_in} 入住，{check_out} 退房）：\n"
    items = []
    lines = []
    for r in rows:
        price = f"￥{float(r['min_price']):.0f}起"
        s = {"5": "五星", "4": "四星", "3": "三星"}.get(r["star_rating_code"], r["star_rating_code"])
        lines.append(f"• {r['hotel_name']}（{s}）｜{price}｜{r['address']}")
        items.append(
            _to_card(
                r["hotel_name"],
                [
                    ChatObjectAttribute(label="星级", value=r["star_rating_code"] + "星"),
                    ChatObjectAttribute(label="最低价", value=price),
                    ChatObjectAttribute(label="地址", value=r["address"]),
                    ChatObjectAttribute(label="简介", value=r["summary"]),
                ],
                id_=r["id"],
                subtitle=price,
            )
        )
    obj = _to_card(f"酒店列表 · {star_txt or '全部'}", [], type_="list")
    obj.items = items
    return {"object": obj, "text": head + "\n".join(lines) + "\n回复酒店名我可查看详情。"}


def consult_scenic(text: str, cities: list[str]) -> dict[str, Any]:
    area_id = None
    for c in cities:
        area_id = _area_id_by_city(c)
        if area_id:
            break
    if not area_id:
        for c in S.COMMON_CITIES:
            if c in text:
                area_id = _area_id_by_city(c)
                if area_id:
                    break
    travel_date = S.extract_date(text) or _next_date(1)
    if not area_id:
        return {"object": None, "text": "我可以帮您查景点。请问您想去哪个城市游玩？"}
    rows = fetch_all(
        """
        SELECT s.id, s.scenic_name, s.rating_code, s.scenic_type_code, s.address, s.summary,
               s.open_time, s.close_time, MIN(d.sale_price_amount) AS min_price
        FROM scenic_spots s
        JOIN scenic_ticket_types t ON t.scenic_spot_id = s.id AND t.status_code = 'active'
        JOIN scenic_ticket_daily d ON d.ticket_type_id = t.id
        WHERE s.area_id = %s AND s.status_code = 'active'
          AND d.business_date = %s AND d.status_code = 'active' AND d.available_inventory > 0
        GROUP BY s.id
        ORDER BY min_price ASC, s.id ASC
        LIMIT 5
        """,
        (area_id, travel_date),
    )
    if not rows:
        return {"object": None, "text": f"{travel_date} 该城市暂无可订门票，换个日期或城市试试？"}
    head = f"为您找到 {len(rows)} 个景点（{travel_date} 游玩）：\n"
    items, lines = [], []
    for r in rows:
        price = f"￥{float(r['min_price']):.0f}起"
        lines.append(f"• {r['scenic_name']}（{r['rating_code']}）｜{price}｜{r['address']}")
        items.append(
            _to_card(
                r["scenic_name"],
                [
                    ChatObjectAttribute(label="等级", value=r["rating_code"]),
                    ChatObjectAttribute(label="票价", value=price),
                    ChatObjectAttribute(label="开放时间", value=f"{r['open_time']}-{r['close_time']}"),
                    ChatObjectAttribute(label="简介", value=r["summary"]),
                ],
                id_=r["id"],
                subtitle=price,
            )
        )
    obj = _to_card("景点列表", [], type_="list")
    obj.items = items
    return {"object": obj, "text": head + "\n".join(lines)}


def consult_train(text: str, train_no: str | None, cities: list[str]) -> dict[str, Any]:
    """火车票咨询：优先按车次号查询，其次按出发-到达城市 + 日期。"""
    if train_no:
        row = fetch_one(
            """
            SELECT d.id AS departure_id, r.train_no, d.departure_time, d.arrival_time,
                   r.duration_minutes,
                   dep.area_full_name AS dep_city, arr.area_full_name AS arr_city,
                   MIN(i.sale_price_amount) AS min_price,
                   GROUP_CONCAT(DISTINCT i.seat_class_code) AS seats
            FROM train_routes r
            JOIN train_departures d ON d.train_route_id = r.id AND d.status_code='scheduled'
            JOIN train_seat_inventory i ON i.train_departure_id = d.id AND i.status_code='active'
            JOIN areas dep ON dep.id = r.departure_area_id
            JOIN areas arr ON arr.id = r.arrival_area_id
            WHERE r.train_no = %s AND r.status_code='active'
              AND i.available_inventory > 0 AND d.departure_time >= NOW()
            GROUP BY d.id
            ORDER BY d.departure_time ASC
            LIMIT 1
            """,
            (train_no,),
        )
        if row is None:
            return {"object": None, "text": f"未查询到车次 {train_no} 的可售信息，可能已发车或无票。"}
        seats = (row["seats"] or "").split(",")
        seat_txt = "、".join({"second_class": "二等座", "first_class": "一等座", "business": "商务座"}.get(s, s) for s in seats)
        t_dep = row["departure_time"].strftime("%Y-%m-%d %H:%M")
        t_arr = row["arrival_time"].strftime("%H:%M")
        dep_city = _city_name(row["dep_city"])
        arr_city = _city_name(row["arr_city"])
        text_out = (f"车次 {row['train_no']}：{dep_city} → {arr_city}\n"
                    f"出发 {t_dep}，到达 {t_arr}，全程约 {row['duration_minutes']} 分钟\n"
                    f"座位等级：{seat_txt or '暂无'}，最低 ￥{float(row['min_price']):.0f}")
        obj = _to_card(
            f"{row['train_no']} {dep_city}→{arr_city}",
            [
                ChatObjectAttribute(label="出发", value=t_dep),
                ChatObjectAttribute(label="到达", value=t_arr),
                ChatObjectAttribute(label="历时", value=f"{row['duration_minutes']}分钟"),
                ChatObjectAttribute(label="座位", value=seat_txt),
                ChatObjectAttribute(label="最低价", value=f"￥{float(row['min_price']):.0f}"),
            ],
            type_="product", id_=row["departure_id"],
        )
        return {"object": obj, "text": text_out}
    # 按城市查最近班次
    dep_id = arr_id = None
    if len(cities) >= 2:
        dep_id = _area_id_by_city(cities[0])
        arr_id = _area_id_by_city(cities[1])
    dep_date = S.extract_date(text) or _next_date(1)
    if not (dep_id and arr_id):
        return {"object": None, "text": "查询火车票需要出发城市和到达城市，例如：北京到上海的高铁。"}
    rows = fetch_all(
        """
        SELECT d.id, r.train_no, d.departure_time, d.arrival_time, r.duration_minutes,
               MIN(i.sale_price_amount) AS min_price,
               GROUP_CONCAT(DISTINCT i.seat_class_code) AS seats
        FROM train_routes r
        JOIN train_departures d ON d.train_route_id = r.id AND d.status_code='scheduled'
        JOIN train_seat_inventory i ON i.train_departure_id = d.id AND i.status_code='active'
        WHERE r.departure_area_id=%s AND r.arrival_area_id=%s AND r.status_code='active'
          AND DATE(d.departure_time)=%s AND i.available_inventory>0
        GROUP BY d.id ORDER BY d.departure_time ASC LIMIT 5
        """,
        (dep_id, arr_id, dep_date),
    )
    if not rows:
        return {"object": None, "text": f"{dep_date} 该线路暂无可售车次。"}
    lines = []
    for r in rows:
        seats = (r["seats"] or "").split(",")
        seat_txt = "/".join({"second_class": "二等座", "first_class": "一等座", "business": "商务座"}.get(s, s) for s in seats)
        lines.append(f"• {r['train_no']} {r['departure_time'].strftime('%H:%M')}→{r['arrival_time'].strftime('%H:%M')}（{seat_txt}）￥{float(r['min_price']):.0f}")
    return {"object": None, "text": f"{dep_date} 该线路车次：\n" + "\n".join(lines)}


def consult_flight(text: str, flight_no: str | None, cities: list[str]) -> dict[str, Any]:
    dep_id = arr_id = None
    if len(cities) >= 2:
        dep_id = _area_id_by_city(cities[0])
        arr_id = _area_id_by_city(cities[1])
    dep_date = S.extract_date(text) or _next_date(1)
    if not (dep_id and arr_id):
        return {"object": None, "text": "查询机票需要出发城市和到达城市，例如：北京到上海的机票。"}
    rows = fetch_all(
        """
        SELECT d.id, r.flight_no, r.airline_code, d.departure_time, d.arrival_time,
               r.duration_minutes,
               MIN(i.sale_price_amount) AS min_price,
               GROUP_CONCAT(DISTINCT i.cabin_class_code) AS cabins
        FROM flight_routes r
        JOIN flight_departures d ON d.flight_route_id=r.id AND d.status_code='scheduled'
        JOIN flight_cabin_inventory i ON i.flight_departure_id=d.id AND i.status_code='active'
        WHERE r.departure_area_id=%s AND r.arrival_area_id=%s AND r.status_code='active'
          AND DATE(d.departure_time)=%s AND i.available_inventory>0
        GROUP BY d.id ORDER BY d.departure_time ASC LIMIT 5
        """,
        (dep_id, arr_id, dep_date),
    )
    if not rows:
        return {"object": None, "text": f"{dep_date} 该航线暂无可售航班。"}
    lines = []
    for r in rows:
        cabins = (r["cabins"] or "").split(",")
        cab_txt = "/".join({"economy": "经济舱", "business": "商务舱"}.get(c, c) for c in cabins)
        lines.append(f"• {r['flight_no']} {r['departure_time'].strftime('%H:%M')}→{r['arrival_time'].strftime('%H:%M')}（{cab_txt}）￥{float(r['min_price']):.0f}")
    return {"object": None, "text": f"{dep_date} 该航线航班：\n" + "\n".join(lines)}


def consult_bus(text: str, cities: list[str]) -> dict[str, Any]:
    dep_id = arr_id = None
    if len(cities) >= 2:
        dep_id = _area_id_by_city(cities[0])
        arr_id = _area_id_by_city(cities[1])
    dep_date = S.extract_date(text) or _next_date(1)
    if not (dep_id and arr_id):
        return {"object": None, "text": "查询汽车票需要出发城市和到达城市，例如：北京到天津的汽车票。"}
    rows = fetch_all(
        """
        SELECT d.id, r.route_name, d.departure_time, d.arrival_time, r.duration_minutes,
               i.sale_price_amount, i.available_inventory
        FROM bus_routes r
        JOIN bus_departures d ON d.bus_route_id=r.id AND d.status_code='scheduled'
        JOIN bus_seat_inventory i ON i.bus_departure_id=d.id AND i.status_code='active'
        WHERE r.departure_area_id=%s AND r.arrival_area_id=%s AND r.status_code='active'
          AND DATE(d.departure_time)=%s AND i.available_inventory>0
        ORDER BY d.departure_time ASC LIMIT 5
        """,
        (dep_id, arr_id, dep_date),
    )
    if not rows:
        return {"object": None, "text": f"{dep_date} 该线路暂无可售班次。"}
    lines = [f"• {r['route_name']} {r['departure_time'].strftime('%H:%M')}→{r['arrival_time'].strftime('%H:%M')} ￥{float(r['sale_price_amount']):.0f}" for r in rows]
    return {"object": None, "text": f"{dep_date} 该线路班次：\n" + "\n".join(lines)}


def consult_transfer(text: str, cities: list[str]) -> dict[str, Any]:
    area_id = None
    for c in cities:
        area_id = _area_id_by_city(c)
        if area_id:
            break
    biz_date = S.extract_date(text) or _next_date(1)
    if not area_id:
        return {"object": None, "text": "查询接送服务需要服务城市，例如：三亚的机场接机。"}
    rows = fetch_all(
        """
        SELECT s.id, s.service_name, s.service_type_code, s.vehicle_type_code,
               s.passenger_capacity, c.available_inventory
        FROM transfer_services s
        JOIN transfer_capacity_calendar c ON c.transfer_service_id=s.id
        WHERE s.area_id=%s AND s.status_code='active'
          AND c.business_date=%s AND c.status_code='active' AND c.available_inventory>0
        ORDER BY s.vehicle_type_code ASC, s.id ASC LIMIT 5
        """,
        (area_id, biz_date),
    )
    if not rows:
        return {"object": None, "text": f"{biz_date} 该城市暂无可订接送服务。"}
    svc_map = {"airport_pickup": "机场接机", "airport_dropoff": "机场送机", "charter_daily": "包车一日游", "station_transfer": "车站接送"}
    veh_map = {"economy": "经济型", "comfort": "舒适型", "business": "商务型", "van": "商务车"}
    lines = [f"• {r['service_name']}（{svc_map.get(r['service_type_code'], r['service_type_code'])}，{veh_map.get(r['vehicle_type_code'], r['vehicle_type_code'])}，可坐{r['passenger_capacity']}人）" for r in rows]
    return {"object": None, "text": f"{biz_date} 该城市接送服务：\n" + "\n".join(lines)}


# 信息检索分派表
CONSULT_DISPATCH = {
    "consult_hotel": consult_hotel,
    "consult_scenic": consult_scenic,
    "consult_train": consult_train,
    "consult_flight": consult_flight,
    "consult_bus": consult_bus,
    "consult_transfer": consult_transfer,
}


def handle_consult(intent: str, text: str, extracted: dict[str, Any]) -> dict[str, Any]:
    handler = CONSULT_DISPATCH.get(intent)
    if not handler:
        return {"object": None, "text": "暂不支持该类产品咨询。"}
    cities = extracted.get("cities", [])
    star = extracted.get("star_rating")
    train_no = extracted.get("train_no")
    flight_no = extracted.get("flight_no")
    if intent == "consult_hotel":
        return handler(text, cities, star)
    if intent == "consult_scenic":
        return handler(text, cities)
    if intent == "consult_train":
        return handler(text, train_no, cities)
    if intent == "consult_flight":
        return handler(text, flight_no, cities)
    if intent == "consult_bus":
        return handler(text, cities)
    if intent == "consult_transfer":
        return handler(text, cities)
    return {"object": None, "text": "暂不支持该类产品咨询。"}
