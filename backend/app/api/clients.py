from fastapi import APIRouter, Depends, HTTPException, Response, status
import re
from sqlmodel import Session, select

from app.core.security import (
    get_accessible_client_ids,
    get_current_user,
    require_admin,
    require_client_access,
)
from app.db.session import get_session
from app.models.entities import Client, ClientMembership, FinancialYear, User
from app.schemas.api import (
    ClientCreateRequest,
    ClientRead,
    FinancialYearCreateRequest,
    FinancialYearRead,
    MembershipCreateRequest,
    MembershipRead,
)
from app.services.gst_validator import (
    GSTIN_CHARSET,
    GSTIN_FORMAT_RE,
    VALID_STATE_CODES,
    compute_gstin_checksum,
)

router = APIRouter(prefix="/api/clients", tags=["clients"])


def _validate_client_gstin(raw_gstin: str) -> str:
    gstin = raw_gstin.strip().upper()
    if not GSTIN_FORMAT_RE.match(gstin):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"GSTIN '{gstin}' does not match the 15-character Indian GSTIN format.",
        )
    if gstin[:2] not in VALID_STATE_CODES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"GSTIN '{gstin}' has invalid state code '{gstin[:2]}'.",
        )
    if any(ch not in GSTIN_CHARSET for ch in gstin):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"GSTIN '{gstin}' contains invalid characters.",
        )
    expected = compute_gstin_checksum(gstin[:14])
    if gstin[14] != expected:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"GSTIN '{gstin}' failed Mod-36 checksum (expected '{expected}', found '{gstin[14]}').",
        )
    return gstin


@router.get("", response_model=list[ClientRead])
def list_clients(
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> list[ClientRead]:
    accessible_ids = get_accessible_client_ids(current_user, session)
    stmt = select(Client).order_by(Client.name)
    if accessible_ids is not None:
        if not accessible_ids:
            return []
        stmt = stmt.where(Client.id.in_(accessible_ids))  # type: ignore[union-attr]
    clients = session.exec(stmt).all()
    return [ClientRead.model_validate(c) for c in clients]


@router.post("", response_model=ClientRead, status_code=status.HTTP_201_CREATED)
def create_client(
    payload: ClientCreateRequest,
    _admin: User = Depends(require_admin),
    session: Session = Depends(get_session),
) -> ClientRead:
    name = payload.name.strip()
    if not name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Client name cannot be blank.",
        )
    gstin = _validate_client_gstin(payload.gstin)
    client = Client(
        name=name,
        gstin=gstin,
        state_code=gstin[:2],
    )
    session.add(client)
    session.commit()
    session.refresh(client)
    return ClientRead.model_validate(client)


@router.get("/{client_id}/financial-years", response_model=list[FinancialYearRead])
def list_financial_years(
    client_id: int,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> list[FinancialYearRead]:
    require_client_access(client_id, current_user, session)
    fys = session.exec(
        select(FinancialYear)
        .where(FinancialYear.client_id == client_id)
        .order_by(FinancialYear.start_date.desc())
    ).all()
    return [FinancialYearRead.model_validate(fy) for fy in fys]


@router.post(
    "/{client_id}/financial-years",
    response_model=FinancialYearRead,
    status_code=status.HTTP_201_CREATED,
)
def create_financial_year(
    client_id: int,
    payload: FinancialYearCreateRequest,
    _admin: User = Depends(require_admin),
    session: Session = Depends(get_session),
) -> FinancialYearRead:
    client = session.get(Client, client_id)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Client {client_id} not found.",
        )
    label = payload.label.strip()
    if not label:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Financial year label cannot be blank.",
        )
    if payload.start_date >= payload.end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Financial year start_date must be before end_date.",
        )
    match = re.fullmatch(r"(\d{4})-(\d{2})", label)
    expected_start = int(match.group(1)) if match else None
    expected_end = (expected_start + 1) % 100 if expected_start is not None else None
    if not match or int(match.group(2)) != expected_end or payload.start_date.isoformat() != f"{expected_start}-04-01" or payload.end_date.isoformat() != f"{expected_start + 1}-03-31":
        raise HTTPException(status_code=422, detail="Financial year must use YYYY-YY and span April 1 through March 31 of the following year.")
    existing = session.exec(
        select(FinancialYear).where(
            FinancialYear.client_id == client_id,
            FinancialYear.label == label,
        )
    ).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Financial year '{label}' already exists for client {client_id}.",
        )
    fy = FinancialYear(
        client_id=client_id,
        label=label,
        start_date=payload.start_date,
        end_date=payload.end_date,
    )
    session.add(fy)
    session.commit()
    session.refresh(fy)
    return FinancialYearRead.model_validate(fy)


@router.get("/{client_id}/memberships", response_model=list[MembershipRead])
def list_memberships(
    client_id: int,
    _admin: User = Depends(require_admin),
    session: Session = Depends(get_session),
) -> list[MembershipRead]:
    client = session.get(Client, client_id)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Client {client_id} not found.",
        )
    memberships = session.exec(
        select(ClientMembership).where(ClientMembership.client_id == client_id)
    ).all()
    if not memberships:
        return []
    user_ids = [m.user_id for m in memberships]
    users = session.exec(
        select(User).where(User.id.in_(user_ids))  # type: ignore[union-attr]
    ).all()
    users_by_id = {u.id: u for u in users if u.id is not None}
    rows: list[MembershipRead] = []
    for m in memberships:
        u = users_by_id.get(m.user_id)
        if u is None:
            continue
        rows.append(
            MembershipRead(
                id=m.id,  # type: ignore[arg-type]
                user_id=m.user_id,
                client_id=m.client_id,
                user_email=u.email,
                user_full_name=u.full_name,
                user_role=u.role,
            )
        )
    return rows


@router.post(
    "/{client_id}/memberships",
    response_model=MembershipRead,
    status_code=status.HTTP_201_CREATED,
)
def assign_membership(
    client_id: int,
    payload: MembershipCreateRequest,
    _admin: User = Depends(require_admin),
    session: Session = Depends(get_session),
) -> MembershipRead:
    client = session.get(Client, client_id)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Client {client_id} not found.",
        )
    user = session.get(User, payload.user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User {payload.user_id} not found.",
        )
    existing = session.exec(
        select(ClientMembership).where(
            ClientMembership.client_id == client_id,
            ClientMembership.user_id == payload.user_id,
        )
    ).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"User '{user.email}' is already assigned to this client.",
        )
    membership = ClientMembership(user_id=payload.user_id, client_id=client_id)
    session.add(membership)
    session.commit()
    session.refresh(membership)
    return MembershipRead(
        id=membership.id,  # type: ignore[arg-type]
        user_id=membership.user_id,
        client_id=membership.client_id,
        user_email=user.email,
        user_full_name=user.full_name,
        user_role=user.role,
    )


@router.delete(
    "/{client_id}/memberships/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_membership(
    client_id: int,
    user_id: int,
    _admin: User = Depends(require_admin),
    session: Session = Depends(get_session),
) -> Response:
    membership = session.exec(
        select(ClientMembership).where(
            ClientMembership.client_id == client_id,
            ClientMembership.user_id == user_id,
        )
    ).first()
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Membership not found.",
        )
    session.delete(membership)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
