from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from app.core.security import (
    get_accessible_client_ids,
    get_current_user,
    require_client_access,
)
from app.db.session import get_session
from app.models.entities import Client, FinancialYear, User
from app.schemas.api import ClientRead, FinancialYearRead

router = APIRouter(prefix="/api/clients", tags=["clients"])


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
