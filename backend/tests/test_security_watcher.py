import json
from pathlib import Path
from typing import Generator

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from app.core.security import DEFAULT_DEV_SECRET, validate_jwt_secret
from app.db.seed import CLIENT_A_GSTIN, CLIENT_B_GSTIN, seed_database
from app.db.session import get_session
from app.main import app
from app.models.entities import Client, Document, FailedIngestion, User
from app.services import watcher
from app.services.watcher import scan_watch_folder_once

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SAMPLE_DIR = REPO_ROOT / "sample_data"
GROUND_TRUTH = json.loads((SAMPLE_DIR / "ground_truth.json").read_text(encoding="utf-8"))


def _clean_pdf_for_buyer(buyer_gstin: str) -> bytes:
    entry = next(
        e
        for e in GROUND_TRUTH
        if e["file_type"] == "pdf"
        and e["buyer_gstin"] == buyer_gstin
        and not e["planted_errors"]
    )
    return (SAMPLE_DIR / entry["relative_path"]).read_bytes()


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[dict, None, None]:
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("SEED_ON_STARTUP", "false")
    monkeypatch.setenv("JWT_SECRET", "test-only-strong-jwt-secret-value-123456")

    db_path = tmp_path / "test_watch.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _fk(dbapi_conn, _rec) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        seed_database(session=session, load_samples=False)
        client_a = session.exec(select(Client).where(Client.gstin == CLIENT_A_GSTIN)).one()
        client_b = session.exec(select(Client).where(Client.gstin == CLIENT_B_GSTIN)).one()

        def _override() -> Generator[Session, None, None]:
            yield session

        app.dependency_overrides[get_session] = _override
        with TestClient(app) as tc:
            yield {
                "tc": tc,
                "session": session,
                "engine": engine,
                "client_a": client_a,
                "client_b": client_b,
            }
        app.dependency_overrides.clear()


def _login(tc: TestClient, email: str, password: str) -> dict:
    return tc.post("/api/auth/login", json={"email": email, "password": password})


def test_jwt_secret_is_always_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEED_ON_STARTUP", "true")
    for bad in ("", DEFAULT_DEV_SECRET, "too-short"):
        monkeypatch.setenv("JWT_SECRET", bad)
        with pytest.raises(RuntimeError):
            validate_jwt_secret()

    monkeypatch.setenv("JWT_SECRET", "a-strong-non-default-secret-99999")
    assert validate_jwt_secret() == "a-strong-non-default-secret-99999"


def test_forced_password_change_blocks_application_api(env: dict) -> None:
    tc: TestClient = env["tc"]
    login = _login(tc, "staff.a@ca-firm.local", "staff123")
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    assert tc.get("/api/auth/me", headers=headers).status_code == 200
    blocked = tc.get("/api/clients", headers=headers)
    assert blocked.status_code == 403
    assert "Change your password" in blocked.json()["detail"]

    changed = tc.post(
        "/api/auth/change-password",
        headers=headers,
        json={"current_password": "staff123", "new_password": "A-new-password-2026"},
    )
    assert changed.status_code == 200
    assert tc.get("/api/clients", headers=headers).status_code == 200


def test_login_rate_limiting_returns_429(env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    tc: TestClient = env["tc"]
    monkeypatch.setenv("LOGIN_RATE_LIMIT_MAX_ATTEMPTS", "3")
    monkeypatch.setenv("LOGIN_RATE_LIMIT_WINDOW_SECONDS", "60")

    for _ in range(3):
        r = _login(tc, "staff.a@ca-firm.local", "wrong-password")
        assert r.status_code == 401

    blocked = _login(tc, "staff.a@ca-firm.local", "staff123")
    assert blocked.status_code == 429

    # Different email is unaffected
    other = _login(tc, "staff.b@ca-firm.local", "staff123")
    assert other.status_code == 200


def test_password_length_and_must_change_password_flow(env: dict) -> None:
    tc: TestClient = env["tc"]

    # Seeded user must change password
    login_resp = _login(tc, "staff.a@ca-firm.local", "staff123")
    assert login_resp.status_code == 200
    assert login_resp.json()["user"]["must_change_password"] is True
    staff_hdr = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

    # bcrypt's 72-byte limit is surfaced as request validation, not a server error.
    too_long = tc.post(
        "/api/auth/change-password",
        headers=staff_hdr,
        json={"current_password": "staff123", "new_password": "A" * 73},
    )
    assert too_long.status_code == 422

    # Short new password rejected with 422
    assert (
        tc.post(
            "/api/auth/change-password",
            headers=staff_hdr,
            json={"current_password": "staff123", "new_password": "short"},
        ).status_code
        == 422
    )
    # Wrong current password rejected with 401
    assert (
        tc.post(
            "/api/auth/change-password",
            headers=staff_hdr,
            json={"current_password": "wrong", "new_password": "NewStrongPassword!1"},
        ).status_code
        == 401
    )
    # Valid change clears must_change_password
    ok = tc.post(
        "/api/auth/change-password",
        headers=staff_hdr,
        json={"current_password": "staff123", "new_password": "NewStrongPassword!1"},
    )
    assert ok.status_code == 200
    assert ok.json()["must_change_password"] is False

    # Admin creating user with short password fails with 422; reset sets must_change_password
    session: Session = env["session"]
    admin_user = session.exec(select(User).where(User.email == "admin@ca-firm.local")).one()
    admin_user.must_change_password = False
    session.add(admin_user)
    session.commit()
    admin_login = _login(tc, "admin@ca-firm.local", "admin123")
    admin_hdr = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}
    assert (
        tc.post(
            "/api/users",
            headers=admin_hdr,
            json={"email": "new@local", "full_name": "New", "password": "short"},
        ).status_code
        == 422
    )
    staff_id = ok.json()["id"]
    reset = tc.patch(
        f"/api/users/{staff_id}",
        headers=admin_hdr,
        json={"password": "ResetPassword!2026"},
    )
    assert reset.status_code == 200
    assert reset.json()["must_change_password"] is True


def test_per_client_watcher_and_failed_ingestions_endpoint(
    env: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tc: TestClient = env["tc"]
    session: Session = env["session"]
    engine = env["engine"]
    client_a: Client = env["client_a"]
    client_b: Client = env["client_b"]
    monkeypatch.setattr(watcher, "FILE_STABILITY_DELAY_SECONDS", 0.01)

    watch_root = tmp_path / "watched"
    dir_a = watch_root / str(client_a.id)
    dir_b = watch_root / "client-b-kaveri-foods"
    dir_unknown = watch_root / "mystery-client"
    for d in (dir_a, dir_b, dir_unknown):
        d.mkdir(parents=True)

    (dir_a / "a_good.pdf").write_bytes(_clean_pdf_for_buyer(CLIENT_A_GSTIN))
    (dir_a / "a_fake.pdf").write_bytes(b"not really a pdf")
    (dir_b / "b_good.pdf").write_bytes(_clean_pdf_for_buyer(CLIENT_B_GSTIN))
    (dir_unknown / "orphan.pdf").write_bytes(_clean_pdf_for_buyer(CLIENT_A_GSTIN))

    ingested = scan_watch_folder_once(watch_root, db_engine=engine)
    assert ingested == 2

    # Processed & failed moves happened in the right per-client subfolders
    assert len(list((dir_a / "processed").glob("*a_good.pdf"))) == 1
    assert len(list((dir_a / "failed").glob("*a_fake.pdf"))) == 1
    assert len(list((dir_b / "processed").glob("*b_good.pdf"))) == 1
    assert len(list((watch_root / "failed").glob("*orphan.pdf"))) == 1

    # Documents routed strictly to matching client IDs
    docs_a = session.exec(select(Document).where(Document.client_id == client_a.id)).all()
    docs_b = session.exec(select(Document).where(Document.client_id == client_b.id)).all()
    assert [d.original_filename for d in docs_a] == ["a_good.pdf"]
    assert [d.original_filename for d in docs_b] == ["b_good.pdf"]

    # FailedIngestion rows recorded for both bad signature and unmatched subfolder
    all_failures = session.exec(select(FailedIngestion)).all()
    assert len(all_failures) == 2

    # Endpoint respects per-client isolation
    for u in session.exec(select(User)).all():
        u.must_change_password = False
        session.add(u)
    session.commit()
    admin_hdr = {"Authorization": f"Bearer {_login(tc, 'admin@ca-firm.local', 'admin123').json()['access_token']}"}
    staff_a_hdr = {"Authorization": f"Bearer {_login(tc, 'staff.a@ca-firm.local', 'staff123').json()['access_token']}"}

    assert len(tc.get("/api/documents/failed", headers=admin_hdr).json()) == 2
    staff_a_failed = tc.get("/api/documents/failed", headers=staff_a_hdr).json()
    assert len(staff_a_failed) == 1
    assert staff_a_failed[0]["filename"] == "a_fake.pdf"
    assert staff_a_failed[0]["source"] == "watcher"
    assert (
        tc.get(f"/api/documents/failed?client_id={client_b.id}", headers=staff_a_hdr).status_code
        == 403
    )


def test_watcher_stability_window_is_2_5_to_3_seconds() -> None:
    assert 2.5 <= watcher.FILE_STABILITY_DELAY_SECONDS <= 3.0


def test_watcher_skips_truncated_and_changing_pdfs_until_complete(
    env: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session: Session = env["session"]
    engine = env["engine"]
    client_a: Client = env["client_a"]
    monkeypatch.setattr(watcher, "FILE_STABILITY_DELAY_SECONDS", 0.02)

    watch_root = tmp_path / "watched-slow"
    dir_a = watch_root / str(client_a.id)
    dir_a.mkdir(parents=True)
    target = dir_a / "slow.pdf"
    pdf_bytes = _clean_pdf_for_buyer(CLIENT_A_GSTIN)
    truncated = pdf_bytes[: len(pdf_bytes) // 2]
    assert b"%%EOF" not in truncated[-watcher._PDF_EOF_WINDOW_BYTES :]

    # First pass: truncated PDF has no %%EOF near its tail and is left untouched.
    target.write_bytes(truncated)
    assert scan_watch_folder_once(watch_root, db_engine=engine) == 0
    assert target.exists()
    failures = session.exec(
        select(FailedIngestion).where(FailedIngestion.filename == "slow.pdf")
    ).all()
    assert failures == []

    # Second pass: the PDF becomes complete, but another write lands during the
    # stability window, so (size, mtime_ns) does not stay unchanged.
    target.write_bytes(pdf_bytes)
    sleep_delays: list[float] = []

    def mutating_sleep(seconds: float) -> None:
        sleep_delays.append(seconds)
        with target.open("ab") as handle:
            handle.write(b"\n")

    monkeypatch.setattr(watcher.time, "sleep", mutating_sleep)
    assert scan_watch_folder_once(watch_root, db_engine=engine) == 0
    assert sleep_delays == [0.02]
    assert target.exists()
    assert not list((dir_a / "processed").glob("*slow.pdf"))

    # Third pass: file is complete and unchanged across the window -> ingested once.
    target.write_bytes(pdf_bytes)
    monkeypatch.setattr(watcher.time, "sleep", lambda _seconds: None)
    assert scan_watch_folder_once(watch_root, db_engine=engine) == 1
    assert list((dir_a / "processed").glob("*slow.pdf"))
    docs = session.exec(select(Document).where(Document.client_id == client_a.id)).all()
    assert [doc.original_filename for doc in docs] == ["slow.pdf"]
