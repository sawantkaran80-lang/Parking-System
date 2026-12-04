"""Admin-only CRUD router for registered society vehicles."""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User, Vehicle, VehicleLog
from app.schemas import VehicleCreate, VehicleResponse, VehicleUpdate
from app.security import require_admin
from app.services import normalize_plate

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
