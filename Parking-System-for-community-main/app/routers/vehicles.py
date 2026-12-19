"""Admin-only CRUD router for registered society vehicles."""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.models import User, Vehicle, VehicleLog
from app.schemas import (
    VehicleCreate,
    VehicleLogResponse,
    VehicleLookupResponse,
    VehicleResponse,
    VehicleUpdate,
)
from app.security import require_admin, require_guard_or_admin
from app.services import normalize_plate, verify_plate

router = APIRouter(prefix="/vehicles", tags=["Vehicles"])


@router.get("", response_model=List[VehicleResponse])
def list_vehicles(
    search: Optional[str] = Query(default=None, description="Filter by plate, owner, or flat."),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """List all registered vehicles (admin only)."""
    query = db.query(Vehicle).order_by(Vehicle.id.desc())
    if search:
        term = f"%{search.strip()}%"
        query = query.filter(
            Vehicle.reg_number.ilike(term)
            | Vehicle.owner_name.ilike(term)
            | Vehicle.flat_number.ilike(term)
        )
    return query.all()


@router.get("/check", response_model=VehicleLookupResponse)
def check_vehicle_plate(
    number: str = Query(..., min_length=1, description="Plate number to verify."),
    db: Session = Depends(get_db),
    _: User = Depends(require_guard_or_admin),
):
    """Quickly verify whether a plate is registered and return its recent gate logs."""
    normalized = normalize_plate(number)
    if len(normalized) < 4:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter at least 4 alphanumeric characters for the plate number.",
        )

    matched_vehicle = verify_plate(db, normalized)
    if matched_vehicle is None:
        match_type = "none"
    elif matched_vehicle.reg_number == normalized:
        match_type = "exact"
    else:
        match_type = "fuzzy"
    log_query = db.query(VehicleLog).options(joinedload(VehicleLog.vehicle))
    if matched_vehicle is not None:
        log_query = log_query.filter(
            (VehicleLog.vehicle_id == matched_vehicle.id)
            | (VehicleLog.detected_number == normalized)
        )
    else:
        log_query = log_query.filter(VehicleLog.detected_number == normalized)

    recent_rows = (
        log_query.order_by(VehicleLog.timestamp.desc(), VehicleLog.id.desc())
        .limit(5)
        .all()
    )
    recent_logs = [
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
        for row in recent_rows
    ]

    return VehicleLookupResponse(
        queried_number=normalized,
        registered=matched_vehicle is not None,
        match_type=match_type,
        vehicle=matched_vehicle,
        recent_logs=recent_logs,
    )


@router.get("/{vehicle_id}", response_model=VehicleResponse)
def get_vehicle(
    vehicle_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Fetch a single registered vehicle by ID (admin only)."""
    vehicle = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()
    if vehicle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vehicle not found.")
    return vehicle


@router.post("", response_model=VehicleResponse, status_code=status.HTTP_201_CREATED)
def create_vehicle(
    payload: VehicleCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Register a new society vehicle (admin only)."""
    normalized = normalize_plate(payload.reg_number)
    if len(normalized) < 4:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Registration number must contain at least 4 alphanumeric characters.",
        )

    existing = db.query(Vehicle).filter(Vehicle.reg_number == normalized).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Vehicle '{normalized}' is already registered.",
        )

    vehicle = Vehicle(
        reg_number=normalized,
        owner_name=payload.owner_name.strip(),
        contact=payload.contact.strip(),
        flat_number=payload.flat_number.strip(),
        vehicle_type=payload.vehicle_type,
    )
    db.add(vehicle)
    db.commit()
    db.refresh(vehicle)
    return vehicle


@router.put("/{vehicle_id}", response_model=VehicleResponse)
def update_vehicle(
    vehicle_id: int,
    payload: VehicleUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Update an existing registered vehicle (admin only)."""
    vehicle = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()
    if vehicle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vehicle not found.")

    if payload.reg_number is not None:
        normalized = normalize_plate(payload.reg_number)
        if len(normalized) < 4:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Registration number must contain at least 4 alphanumeric characters.",
            )
        conflict = (
            db.query(Vehicle)
            .filter(Vehicle.reg_number == normalized, Vehicle.id != vehicle_id)
            .first()
        )
        if conflict is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Vehicle '{normalized}' is already registered.",
            )
        vehicle.reg_number = normalized

    if payload.owner_name is not None:
        vehicle.owner_name = payload.owner_name.strip()
    if payload.contact is not None:
        vehicle.contact = payload.contact.strip()
    if payload.flat_number is not None:
        vehicle.flat_number = payload.flat_number.strip()
    if payload.vehicle_type is not None:
        vehicle.vehicle_type = payload.vehicle_type

    db.commit()
    db.refresh(vehicle)
    return vehicle


@router.delete("/{vehicle_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_vehicle(
    vehicle_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Delete a registered vehicle while preserving historical gate logs (admin only)."""
    vehicle = db.query(Vehicle).filter(Vehicle.id == vehicle_id).first()
    if vehicle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vehicle not found.")

    # Detach historical logs cleanly before removing the vehicle record.
    db.query(VehicleLog).filter(VehicleLog.vehicle_id == vehicle_id).update(
        {VehicleLog.vehicle_id: None}
    )
    db.delete(vehicle)
    db.commit()
