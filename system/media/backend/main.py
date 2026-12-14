"""
媒体发帖平台 - 后端入口
运行: uvicorn main:app --reload --port 8765
"""
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
import os

from database import init_db
from api import accounts, tasks, hotspots, articles

app = FastAPI(title="媒体发帖平台", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(accounts.router, prefix="/api/accounts", tags=["账号管理"])
app.include_router(tasks.router, prefix="/api/tasks", tags=["发帖任务"])
app.include_router(hotspots.router, prefix="/api/hotspots", tags=["热点"])
app.include_router(articles.router, prefix="/api/articles", tags=["文章"])

# 前端静态文件
frontend_dir = os.path.join(os.path.dirname(__file__), "..", "frontend")
if os.path.exists(frontend_dir):
    app.mount("/static", StaticFiles(directory=frontend_dir), name="static")

    @app.get("/", include_in_schema=False)
    def serve_frontend():
        return FileResponse(os.path.join(frontend_dir, "index.html"))


@app.on_event("startup")
async def startup():
    await init_db()
    print("✓ 数据库初始化完成")
    print("✓ 服务启动: http://localhost:8765")
