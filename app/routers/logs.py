"""Router for gate entry/exit logs and daily dashboard statistics."""

import math
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.models import Alert, User, Vehicle, VehicleLog
from app.schemas import PaginatedLogsResponse, StatsResponse, VehicleLogResponse
from app.security import require_guard_or_admin
from app.services import normalize_plate

router = APIRouter(tags=["Logs & Stats"])


@router.get("/logs", response_model=PaginatedLogsResponse)
def list_logs(
    start_date: Optional[date] = Query(default=None, description="Filter from date (YYYY-MM-DD)."),
    end_date: Optional[date] = Query(default=None, description="Filter up to date (YYYY-MM-DD)."),
    number: Optional[str] = Query(default=None, description="Search by vehicle plate number."),
    type: Optional[Literal["ENTRY", "EXIT"]] = Query(default=None, description="Filter ENTRY or EXIT."),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _: User = Depends(require_guard_or_admin),
):
    """Return paginated vehicle entry/exit logs with optional date, plate, and type filters."""
    query = db.query(VehicleLog).options(joinedload(VehicleLog.vehicle))

    if start_date is not None:
        start_dt = datetime.combine(start_date, time.min, tzinfo=timezone.utc)
        query = query.filter(VehicleLog.timestamp >= start_dt)

    if end_date is not None:
        end_dt = datetime.combine(end_date, time.max, tzinfo=timezone.utc)
        query = query.filter(VehicleLog.timestamp <= end_dt)

    if number:
        normalized = normalize_plate(number)
        if normalized:
            query = query.filter(VehicleLog.detected_number.ilike(f"%{normalized}%"))

    if type is not None:
        query = query.filter(VehicleLog.type == type)

    total = query.count()
    total_pages = max(1, math.ceil(total / page_size))
    offset = (page - 1) * page_size

    rows = (
        query.order_by(VehicleLog.timestamp.desc(), VehicleLog.id.desc())
        .offset(offset)
        .limit(page_size)
        .all()
    )

    items = [
        VehicleLogResponse(
            id=row.id,
            vehicle_id=row.vehicle_id,
            detected_number=row.detected_number,
            timestamp=row.timestamp,
            type=row.type,
            confidence=row.confidence,
            owner_name=row.vehicle.owner_name if row.vehicle else None,
            flat_number=row.vehicle.flat_number if row.vehicle else None,
            is_registered=row.vehicle_id is not None,
        )
        for row in rows
    ]

    return PaginatedLogsResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.get("/stats", response_model=StatsResponse)
def get_stats(
    db: Session = Depends(get_db),
    _: User = Depends(require_guard_or_admin),
):
    """Return today's entry/exit counts, unregistered vehicle count, and open alert totals."""
    now_utc = datetime.now(timezone.utc)
    today_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow_start = today_start + timedelta(days=1)

    today_query = db.query(VehicleLog).filter(
        VehicleLog.timestamp >= today_start,
        VehicleLog.timestamp < tomorrow_start,
    )

    today_entries = today_query.filter(VehicleLog.type == "ENTRY").count()
    today_exits = today_query.filter(VehicleLog.type == "EXIT").count()
    unregistered_count = today_query.filter(VehicleLog.vehicle_id.is_(None)).count()
    open_alerts = db.query(Alert).filter(Alert.status == "OPEN").count()
    total_vehicles = db.query(Vehicle).count()

    return StatsResponse(
        date=today_start.date().isoformat(),
        today_entries=today_entries,
        today_exits=today_exits,
        unregistered_count=unregistered_count,
        open_alerts=open_alerts,
        total_vehicles=total_vehicles,
    )
