from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .chat.store import ensure_chat_tables
from .config import APP_PORT
from .routers.chat import router as chat_router
from .routers.marketing import router as marketing_router
from .routers.orders import router as orders_router
from .routers.products import router as products_router
from .routers.refunds import router as refunds_router
from .routers.users import router as users_router

OPENAPI_TAGS = [
    {"name": "chat", "description": "智能客服：对话、会话管理、流式回复、处理轨迹"},
    {"name": "users", "description": "1. 用户中心与会员信息"},
    {"name": "products", "description": "2. 商品搜索、详情与价格查询"},
    {"name": "marketing", "description": "3. 营销与优惠券"},
    {"name": "orders", "description": "4. 交易、订单与支付"},
    {"name": "refunds", "description": "5. 售后与退款"},
]

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """启动时幂等建表并写入 FAQ 种子数据，保证客服能力开箱即用。"""
    try:
        ensure_chat_tables()
    except Exception as exc:  # noqa: BLE001
        # 数据库尚未就绪不应阻断基础商品/订单 API（非功能-可靠性降级）
        print(f"[chat] ensure_chat_tables failed (degraded): {exc}")
    yield


app = FastAPI(title="旅游智能客服系统", version="1.0.0",
              openapi_tags=OPENAPI_TAGS, lifespan=lifespan)

app.include_router(chat_router)
app.include_router(users_router)
app.include_router(products_router)
app.include_router(marketing_router)
app.include_router(orders_router)
app.include_router(refunds_router)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.exception_handler(ValueError)
async def handle_value_error(_, exc: ValueError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def index():
    """前端智能客服演示页面。"""
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(index_file)
    return JSONResponse({"detail": "前端页面未构建，请访问 /docs"}, status_code=404)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=APP_PORT, reload=False)
