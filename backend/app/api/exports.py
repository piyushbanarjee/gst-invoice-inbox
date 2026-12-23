from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from sqlmodel import Session

from app.core.security import get_current_user, require_client_access
from app.db.session import get_session
from app.models.entities import FinancialYear, User
from app.services import exporter

router = APIRouter(prefix="/api/exports", tags=["exports"])


def _validate_scope(
    client_id: int, financial_year_id: int, user: User, session: Session
):
    client = require_client_access(client_id, user, session)
    fy = session.get(FinancialYear, financial_year_id)
    if fy is None or fy.client_id != client_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Financial year {financial_year_id} not found for client {client_id}.",
        )
    return client, fy


@router.get("/csv")
def export_csv(
    client_id: int = Query(...),
    financial_year_id: int = Query(...),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> Response:
    _client, fy = _validate_scope(client_id, financial_year_id, current_user, session)
    invoices = exporter.get_approved_invoices(session, client_id, financial_year_id)
    csv_text = exporter.build_csv(invoices)
    filename = f"gst_approved_client{client_id}_{fy.label}.csv"
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/tally-xml")
def export_tally_xml(
    client_id: int = Query(...),
    financial_year_id: int = Query(...),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> Response:
    client, fy = _validate_scope(client_id, financial_year_id, current_user, session)
    invoices = exporter.get_approved_invoices(session, client_id, financial_year_id)
    xml_bytes = exporter.build_tally_xml(invoices, client)
    filename = f"tally_purchases_client{client_id}_{fy.label}.xml"
    return Response(
        content=xml_bytes,
        media_type="application/xml; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/monthly-register")
def export_monthly_register(
    client_id: int = Query(...),
    financial_year_id: int = Query(...),
    output_format: Literal["json", "csv"] = Query(default="json", alias="format"),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    _client, fy = _validate_scope(client_id, financial_year_id, current_user, session)
    invoices = exporter.get_approved_invoices(session, client_id, financial_year_id)
    register = exporter.build_monthly_register(invoices, client_id, financial_year_id)
    if output_format == "csv":
        csv_text = exporter.build_monthly_register_csv(register)
        filename = f"monthly_register_client{client_id}_{fy.label}.csv"
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    return register
