import asyncio
import logging
import os
from pathlib import Path
import shutil
from uuid import uuid4

from sqlmodel import Session, select

from app.api.documents import ALLOWED_EXTENSIONS, EXT_MIME_MAP, get_upload_dir
from app.db.session import engine
from app.models.entities import (
    Client,
    Document,
    DocumentStatus,
    FinancialYear,
    User,
    UserRole,
)
from app.services.pipeline import process_document

logger = logging.getLogger(__name__)


def _resolve_target_scope(
    session: Session,
) -> tuple[int, int, int] | None:
    """Resolve (client_id, financial_year_id, user_id) for watched-folder ingestion."""
    configured_email = os.getenv("WATCH_FOLDER_USER_EMAIL", "").strip().lower()
    if configured_email:
        user = session.exec(select(User).where(User.email == configured_email, User.is_active == True)).first()  # noqa: E712
    else:
        user = session.exec(select(User).where(User.role == UserRole.ADMIN, User.is_active == True).order_by(User.id)).first()  # noqa: E712
        if user is None:
            logger.warning("Watch folder requires WATCH_FOLDER_USER_EMAIL or an active admin user.")
    if user is None or user.id is None:
        return None

    env_client = os.getenv("WATCH_FOLDER_CLIENT_ID", "").strip()
    client = (
        session.get(Client, int(env_client))
        if env_client.isdigit()
        else session.exec(select(Client).order_by(Client.id)).first()
    )
    if client is None or client.id is None:
        return None

    env_fy = os.getenv("WATCH_FOLDER_FY_ID", "").strip()
    if env_fy.isdigit():
        fy = session.get(FinancialYear, int(env_fy))
        if fy is None or fy.client_id != client.id:
            fy = None
    else:
        fy = session.exec(
            select(FinancialYear)
            .where(FinancialYear.client_id == client.id)
            .order_by(FinancialYear.start_date.desc())
        ).first()
    if fy is None or fy.id is None:
        return None

    return client.id, fy.id, user.id


def scan_watch_folder_once(watch_path: Path) -> int:
    """Ingest any new supported invoice files in watch_path and move them to processed/."""
    if not watch_path.is_dir():
        return 0

    processed_dir = watch_path / "processed"
    failed_dir = watch_path / "failed"
    candidates = sorted(
        p
        for p in watch_path.iterdir()
        if p.is_file()
        and not p.name.startswith(".")
        and p.suffix.lower() in ALLOWED_EXTENSIONS
    )
    if not candidates:
        return 0

    ingested = 0
    with Session(engine) as session:
        scope = _resolve_target_scope(session)
        if scope is None:
            logger.warning("Watch folder skipped: no user/client/FY available yet.")
            return 0
        client_id, fy_id, user_id = scope
        upload_dir = get_upload_dir()

        for src in candidates:
            ext = src.suffix.lower()
            stored_filename = f"{uuid4().hex}{ext}"
            dest = upload_dir / stored_filename
            try:
                from app.api.documents import MAGIC_PREFIXES
                if not src.read_bytes().startswith(MAGIC_PREFIXES[ext]):
                    raise ValueError("File signature does not match extension")
                shutil.copy2(src, dest)
                doc = Document(
                    client_id=client_id,
                    financial_year_id=fy_id,
                    original_filename=src.name,
                    stored_filename=stored_filename,
                    mime_type=EXT_MIME_MAP[ext],
                    file_size_bytes=dest.stat().st_size,
                    status=DocumentStatus.QUEUED,
                    uploaded_by=user_id,
                )
                session.add(doc)
                session.flush()
                process_document(
                    session=session,
                    document=doc,
                    file_path=dest,
                    user_id=user_id,
                )
                processed_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(processed_dir / f"{uuid4().hex[:8]}_{src.name}"))
                ingested += 1
                logger.info("Watch folder ingested %s (status=%s)", src.name, doc.status.value)
            except Exception as exc:
                session.rollback()
                if dest.exists():
                    dest.unlink()
                failed_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(failed_dir / f"{uuid4().hex[:8]}_{src.name}"))
                logger.error("Watch folder failed to ingest %s: %s", src.name, exc)

    return ingested


async def watch_folder_loop(watch_path: Path, interval_seconds: float) -> None:
    watch_path.mkdir(parents=True, exist_ok=True)
    logger.info("Watching folder %s every %.1fs", watch_path, interval_seconds)
    while True:
        try:
            await asyncio.to_thread(scan_watch_folder_once, watch_path)
        except Exception as exc:
            logger.error("Watch folder poll error: %s", exc)
        await asyncio.sleep(interval_seconds)


def start_watcher_if_enabled() -> asyncio.Task | None:
    enabled = os.getenv("WATCH_FOLDER_ENABLED", "false").strip().lower() == "true"
    raw_path = os.getenv("WATCH_FOLDER_PATH", "").strip()
    if not enabled or not raw_path:
        return None
    try:
        interval = max(1.0, float(os.getenv("WATCH_FOLDER_INTERVAL_SECONDS", "5")))
    except ValueError:
        interval = 5.0
    return asyncio.create_task(watch_folder_loop(Path(raw_path), interval))
