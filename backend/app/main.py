from contextlib import asynccontextmanager, suppress
import logging
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import auth, clients, dashboard, documents, exports, invoices
from app.db.seed import seed_database
from app.db.session import create_db_and_tables
from app.services.watcher import start_watcher_if_enabled

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if os.getenv("JWT_SECRET", "dev-only-gst-inbox-secret-change-in-production") == "dev-only-gst-inbox-secret-change-in-production" and os.getenv("SEED_ON_STARTUP", "true").lower() == "false":
        logger.warning("JWT_SECRET is using the default development secret while SEED_ON_STARTUP=false.")
    create_db_and_tables()
    documents.get_upload_dir()
    if os.getenv("SEED_ON_STARTUP", "true").lower() != "false":
        seed_database()
    watcher_task = start_watcher_if_enabled()
    try:
        yield
    finally:
        if watcher_task is not None:
            watcher_task.cancel()
            with suppress(Exception):
                await watcher_task


app = FastAPI(title="GST Invoice Inbox API", version="0.3.0", lifespan=lifespan)

cors_origins = [
    o.strip()
    for o in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
    if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


app.include_router(auth.router)
app.include_router(auth.users_router)
app.include_router(clients.router)
app.include_router(dashboard.router)
app.include_router(documents.router)
app.include_router(invoices.router)
app.include_router(exports.router)
