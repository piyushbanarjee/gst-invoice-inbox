from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func
from sqlmodel import Session, select

from app.core.security import (
    get_accessible_client_ids,
    get_current_user,
    require_client_access,
)
from app.db.session import get_session
from app.models.entities import Document, DocumentStatus, User
from app.schemas.api import DashboardSummary

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("/summary", response_model=DashboardSummary)
def get_dashboard_summary(
    client_id: Optional[int] = Query(default=None),
    financial_year_id: Optional[int] = Query(default=None),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> DashboardSummary:
    stmt = select(Document.status, func.count(Document.id)).group_by(Document.status)

    if client_id is not None:
        require_client_access(client_id, current_user, session)
        stmt = stmt.where(Document.client_id == client_id)
    else:
        accessible_ids = get_accessible_client_ids(current_user, session)
        if accessible_ids is not None:
            if not accessible_ids:
                return DashboardSummary()
            stmt = stmt.where(Document.client_id.in_(accessible_ids))  # type: ignore[union-attr]

    if financial_year_id is not None:
        stmt = stmt.where(Document.financial_year_id == financial_year_id)

    rows = session.exec(stmt).all()
    counts = {status_val: count for status_val, count in rows}
    total = sum(counts.values())
    return DashboardSummary(
        total=total,
        queued=counts.get(DocumentStatus.QUEUED, 0),
        extracted=counts.get(DocumentStatus.EXTRACTED, 0),
        needs_review=counts.get(DocumentStatus.NEEDS_REVIEW, 0),
        approved=counts.get(DocumentStatus.APPROVED, 0),
        rejected=counts.get(DocumentStatus.REJECTED, 0),
    )
