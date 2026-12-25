import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from sqlmodel import Session

from app.core.security import get_current_user, require_client_access
from app.db.session import get_session
from app.models.entities import FinancialYear, User
from app.services import exporter

router = APIRouter(prefix="/api/exports", tags=["exports"])

_EXPOSED_HEADERS = (
    "Content-Disposition, X-Approved-Count, X-Exported-Count, "
    "X-Excluded-Count, X-Excluded-Invoices"
)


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


def _batch_metadata(batch: exporter.ExportBatch) -> dict:
    return {
        "approved_count": batch.approved_count,
        "exported_count": len(batch.exported),
        "excluded_count": len(batch.excluded),
        "excluded_invoices": [item.model_dump(mode="json") for item in batch.excluded],
    }


def _export_headers(filename: str, batch: exporter.ExportBatch) -> dict[str, str]:
    excluded_json = json.dumps(
        [item.model_dump(mode="json") for item in batch.excluded],
        ensure_ascii=True,
        separators=(",", ":"),
    )
    return {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Approved-Count": str(batch.approved_count),
        "X-Exported-Count": str(len(batch.exported)),
        "X-Excluded-Count": str(len(batch.excluded)),
        "X-Excluded-Invoices": excluded_json,
        "Access-Control-Expose-Headers": _EXPOSED_HEADERS,
    }


@router.get("/csv")
def export_csv(
    client_id: int = Query(...),
    financial_year_id: int = Query(...),
    include_metadata: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    _client, fy = _validate_scope(client_id, financial_year_id, current_user, session)
    batch = exporter.evaluate_export_batch(session, client_id, financial_year_id)
    csv_text = exporter.build_csv(batch.exported)
    filename = f"gst_approved_client{client_id}_{fy.label}.csv"
    if include_metadata:
        return {"filename": filename, "content": csv_text, **_batch_metadata(batch)}
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers=_export_headers(filename, batch),
    )


@router.get("/tally-xml")
def export_tally_xml(
    client_id: int = Query(...),
    financial_year_id: int = Query(...),
    include_metadata: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    client, fy = _validate_scope(client_id, financial_year_id, current_user, session)
    batch = exporter.evaluate_export_batch(
        session, client_id, financial_year_id, for_tally=True
    )
    xml_bytes = exporter.build_tally_xml(batch.exported, client)
    filename = f"tally_purchases_client{client_id}_{fy.label}.xml"
    if include_metadata:
        return {
            "filename": filename,
            "content": xml_bytes.decode("utf-8"),
            **_batch_metadata(batch),
        }
    return Response(
        content=xml_bytes,
        media_type="application/xml; charset=utf-8",
        headers=_export_headers(filename, batch),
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
    batch = exporter.evaluate_export_batch(session, client_id, financial_year_id)
    register = exporter.build_monthly_register(
        batch.exported,
        client_id,
        financial_year_id,
        approved_count=batch.approved_count,
        excluded=batch.excluded,
    )
    if output_format == "csv":
        csv_text = exporter.build_monthly_register_csv(register)
        filename = f"monthly_register_client{client_id}_{fy.label}.csv"
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers=_export_headers(filename, batch),
        )
    return register
