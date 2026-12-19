"""Router for viewing and reviewing unregistered-vehicle security alerts."""

import csv
import io
import math
from typing import Literal, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.models import Alert, User
from app.schemas import AlertResponse, AlertUpdate, PaginatedAlertsResponse
from app.security import require_guard_or_admin

router = APIRouter(prefix="/alerts", tags=["Alerts"])


@router.get("", response_model=PaginatedAlertsResponse)
def list_alerts(
    status_filter: Optional[Literal["OPEN", "REVIEWED", "RESOLVED"]] = Query(
        default=None, alias="status"
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _: User = Depends(require_guard_or_admin),
):
    """List alerts (newest first) with optional status filter and pagination."""
    query = db.query(Alert).options(joinedload(Alert.log))

    if status_filter is not None:
        query = query.filter(Alert.status == status_filter)

    total = query.count()
    total_pages = max(1, math.ceil(total / page_size))
    offset = (page - 1) * page_size

    rows = (
        query.order_by(Alert.alert_time.desc(), Alert.id.desc())
        .offset(offset)
        .limit(page_size)
        .all()
    )

    items = [
        AlertResponse(
            id=row.id,
            log_id=row.log_id,
            alert_type=row.alert_type,
            alert_time=row.alert_time,
            status=row.status,
            detected_number=row.log.detected_number if row.log else None,
            movement_type=row.log.type if row.log else None,
            confidence=row.log.confidence if row.log else None,
        )
        for row in rows
    ]

    return PaginatedAlertsResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.get("/export")
def export_alerts_csv(
    status_filter: Optional[Literal["OPEN", "REVIEWED", "RESOLVED"]] = Query(
        default=None, alias="status"
    ),
    db: Session = Depends(get_db),
    _: User = Depends(require_guard_or_admin),
):
    """Export security alerts as a downloadable CSV report."""
    query = db.query(Alert).options(joinedload(Alert.log))
    if status_filter is not None:
        query = query.filter(Alert.status == status_filter)

    rows = query.order_by(Alert.alert_time.desc(), Alert.id.desc()).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        ["Alert ID", "Alert Time (UTC)", "Plate Number", "Alert Type", "Movement", "Confidence (%)", "Status"]
    )
    for row in rows:
        conf = round(float(row.log.confidence or 0.0) * 100, 1) if row.log else ""
        writer.writerow(
            [
                row.id,
                row.alert_time.isoformat() if row.alert_time else "",
                row.log.detected_number if row.log else "",
                row.alert_type,
                row.log.type if row.log else "",
                conf,
                row.status,
            ]
        )

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="security_alerts_report.csv"'},
    )


@router.patch("/{alert_id}", response_model=AlertResponse)
def update_alert_status(
    alert_id: int,
    payload: Optional[AlertUpdate] = Body(default=None),
    db: Session = Depends(get_db),
    _: User = Depends(require_guard_or_admin),
):
    """Mark an alert as reviewed (or update its status)."""
    alert = db.query(Alert).options(joinedload(Alert.log)).filter(Alert.id == alert_id).first()
    if alert is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Alert not found.")

    alert.status = payload.status if payload is not None else "REVIEWED"
    db.commit()
    db.refresh(alert)

    return AlertResponse(
        id=alert.id,
        log_id=alert.log_id,
        alert_type=alert.alert_type,
        alert_time=alert.alert_time,
        status=alert.status,
        detected_number=alert.log.detected_number if alert.log else None,
        movement_type=alert.log.type if alert.log else None,
        confidence=alert.log.confidence if alert.log else None,
    )
