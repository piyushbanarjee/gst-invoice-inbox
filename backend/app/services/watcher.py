import asyncio
import logging
import os
from pathlib import Path
import re
import shutil
import time
from typing import Optional
from uuid import uuid4

from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.api.documents import ALLOWED_EXTENSIONS, EXT_MIME_MAP, MAGIC_PREFIXES, get_upload_dir
from app.db.session import engine as default_engine
from app.models.entities import (
    Client,
    Document,
    DocumentStatus,
    FailedIngestion,
    FinancialYear,
    User,
    UserRole,
)
from app.services.pipeline import process_document

logger = logging.getLogger(__name__)
MAX_WATCH_FILE_BYTES = 20 * 1024 * 1024
_RESERVED_FOLDERS = {"processed", "failed"}
_IGNORED_SUFFIXES = {".part", ".tmp"}
FILE_STABILITY_DELAY_SECONDS = 2.5
_PDF_EOF_WINDOW_BYTES = 2048


def _candidate_files(folder: Path) -> list[Path]:
    return sorted(
        p
        for p in folder.iterdir()
        if p.is_file()
        and not p.name.startswith(".")
        and p.suffix.lower() in ALLOWED_EXTENSIONS
        and not any(p.name.lower().endswith(suffix) for suffix in _IGNORED_SUFFIXES)
    )


def _file_signature(path: Path) -> Optional[tuple[int, int]]:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_size, stat.st_mtime_ns)


def _is_complete_pdf(path: Path, size: int) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(5)
            if not head.startswith(b"%PDF-"):
                return True  # Let signature validation report non-PDF files normally.
            fh.seek(max(0, size - _PDF_EOF_WINDOW_BYTES))
            tail = fh.read()
    except OSError:
        return False
    return b"%%EOF" in tail


def _is_stable_file(path: Path) -> bool:
    """Wait for (size, mtime_ns) to stay unchanged and skip incomplete PDFs."""
    initial = _file_signature(path)
    if initial is None:
        return False
    if path.suffix.lower() == ".pdf" and not _is_complete_pdf(path, initial[0]):
        return False
    time.sleep(FILE_STABILITY_DELAY_SECONDS)
    return _file_signature(path) == initial


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")


def resolve_watcher_user(session: Session) -> User | None:
    configured_email = os.getenv("WATCH_FOLDER_USER_EMAIL", "").strip().lower()
    if configured_email:
        return session.exec(
            select(User).where(User.email == configured_email, User.is_active == True)  # noqa: E712
        ).first()
    user = session.exec(
        select(User)
        .where(User.role == UserRole.ADMIN, User.is_active == True)  # noqa: E712
        .order_by(User.id)
    ).first()
    if user is None:
        logger.warning("Watch folder requires WATCH_FOLDER_USER_EMAIL or an active admin user.")
    return user


def resolve_client_for_folder(session: Session, folder_name: str) -> Client | None:
    """Resolve a watched subfolder to a Client by numeric ID, 'client-<id>', GSTIN, or slug."""
    raw = folder_name.strip()
    if not raw:
        return None
    if raw.isdigit():
        return session.get(Client, int(raw))
    prefix_match = re.fullmatch(r"client[-_](\d+)", raw, re.IGNORECASE)
    if prefix_match:
        return session.get(Client, int(prefix_match.group(1)))

    upper = raw.upper()
    slug = _slugify(raw)
    clients = session.exec(select(Client).order_by(Client.id)).all()
    for client in clients:
        if client.gstin.strip().upper() == upper:
            return client
        if _slugify(client.name) == slug:
            return client
    return None


def _latest_fy_for_client(session: Session, client_id: int) -> FinancialYear | None:
    env_fy = os.getenv("WATCH_FOLDER_FY_ID", "").strip()
    if env_fy.isdigit():
        fy = session.get(FinancialYear, int(env_fy))
        if fy is not None and fy.client_id == client_id:
            return fy
    return session.exec(
        select(FinancialYear)
        .where(FinancialYear.client_id == client_id)
        .order_by(FinancialYear.start_date.desc())
    ).first()


def _record_failure(
    session: Session,
    *,
    filename: str,
    error_message: str,
    client_id: int | None = None,
    financial_year_id: int | None = None,
    source: str = "watcher",
) -> None:
    session.add(
        FailedIngestion(
            client_id=client_id,
            financial_year_id=financial_year_id,
            filename=filename,
            source=source,
            error_message=error_message[:1000],
        )
    )
    session.commit()


def _move_file(src: Path, target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(target_dir / f"{uuid4().hex[:8]}_{src.name}"))


def _ingest_folder_files(
    session: Session,
    folder: Path,
    client: Client,
    fy: FinancialYear,
    user: User,
) -> int:
    candidates = _candidate_files(folder)
    if not candidates:
        return 0

    processed_dir = folder / "processed"
    failed_dir = folder / "failed"
    upload_dir = get_upload_dir()
    ingested = 0

    for src in candidates:
        if not _is_stable_file(src):
            logger.info("Skipping incomplete watch-folder file: %s", src.name)
            continue
        ext = src.suffix.lower()
        stored_filename = f"{uuid4().hex}{ext}"
        dest = upload_dir / stored_filename
        try:
            if src.stat().st_size > MAX_WATCH_FILE_BYTES:
                raise ValueError("File exceeds the 20 MB watched-folder limit.")
            with src.open("rb") as source_file:
                signature = source_file.read(len(MAGIC_PREFIXES[ext]))
            if not signature.startswith(MAGIC_PREFIXES[ext]):
                raise ValueError("File signature does not match extension.")
            shutil.copy2(src, dest)
            doc = Document(
                client_id=client.id,  # type: ignore[arg-type]
                financial_year_id=fy.id,  # type: ignore[arg-type]
                original_filename=src.name[:255],
                stored_filename=stored_filename,
                mime_type=EXT_MIME_MAP[ext],
                file_size_bytes=dest.stat().st_size,
                status=DocumentStatus.QUEUED,
                uploaded_by=user.id,  # type: ignore[arg-type]
            )
            process_document(
                session=session,
                document=doc,
                file_path=dest,
                user_id=user.id,
            )
            _move_file(src, processed_dir)
            ingested += 1
            logger.info(
                "Watch folder ingested %s for client %s (status=%s)",
                src.name,
                client.id,
                doc.status.value,
            )
        except Exception as exc:
            session.rollback()
            if dest.exists():
                dest.unlink()
            _record_failure(
                session,
                filename=src.name,
                error_message=str(exc),
                client_id=client.id,
                financial_year_id=fy.id,
                source="watcher",
            )
            _move_file(src, failed_dir)
            logger.error(
                "Watch folder failed to ingest %s for client %s: %s",
                src.name,
                client.id,
                exc,
            )
    return ingested


def scan_watch_folder_once(
    watch_path: Path,
    db_engine: Engine | None = None,
) -> int:
    """Poll per-client subfolders (<watch_path>/<client_id_or_slug>/) and ingest files."""
    if not watch_path.is_dir():
        return 0

    subdirs = sorted(
        d
        for d in watch_path.iterdir()
        if d.is_dir()
        and not d.name.startswith(".")
        and d.name.lower() not in _RESERVED_FOLDERS
    )

    target_engine = db_engine or default_engine
    ingested = 0
    with Session(target_engine) as session:
        user = resolve_watcher_user(session)
        if user is None or user.id is None:
            logger.warning("Watch folder skipped: no active admin/configured watcher user.")
            return 0

        configured_client_id = os.getenv("WATCH_FOLDER_CLIENT_ID", "").strip()
        if configured_client_id:
            try:
                root_client_id = int(configured_client_id)
            except ValueError:
                logger.error("WATCH_FOLDER_CLIENT_ID must be a numeric client ID")
                root_client_id = 0
            root_client = session.get(Client, root_client_id) if root_client_id else None
            root_fy = (
                _latest_fy_for_client(session, root_client.id)
                if root_client is not None and root_client.id is not None
                else None
            )
            if root_client is None or root_fy is None:
                logger.error("Watch-folder root target client or financial year is unavailable")
            else:
                ingested += _ingest_folder_files(session, watch_path, root_client, root_fy, user)

        for subdir in subdirs:
            client = resolve_client_for_folder(session, subdir.name)
            if client is None or client.id is None:
                for src in _candidate_files(subdir):
                    if not _is_stable_file(src):
                        logger.info("Skipping incomplete watch-folder file: %s", src.name)
                        continue
                    _record_failure(
                        session,
                        filename=f"{subdir.name}/{src.name}",
                        error_message=f"No client matches watched subfolder '{subdir.name}'.",
                        client_id=None,
                        source="watcher",
                    )
                    _move_file(src, watch_path / "failed")
                continue

            fy = _latest_fy_for_client(session, client.id)
            if fy is None or fy.id is None:
                for src in _candidate_files(subdir):
                    if not _is_stable_file(src):
                        logger.info("Skipping incomplete watch-folder file: %s", src.name)
                        continue
                    _record_failure(
                        session,
                        filename=src.name,
                        error_message=f"No financial year configured for client '{client.name}'.",
                        client_id=client.id,
                        source="watcher",
                    )
                    _move_file(src, subdir / "failed")
                continue

            ingested += _ingest_folder_files(session, subdir, client, fy, user)

    return ingested


async def watch_folder_loop(watch_path: Path, interval_seconds: float) -> None:
    logger.info("Watching folders under %s every %.1fs", watch_path, interval_seconds)
    while True:
        try:
            watch_path.mkdir(parents=True, exist_ok=True)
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
