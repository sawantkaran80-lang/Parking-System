"""FastAPI routes for the Parking Map layout editor, live slot status, and manual assignments."""

from datetime import datetime, timezone
from typing import Dict, List, Tuple

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.models import ParkingLayout, ParkingSlot, User, VehicleLog
from app.schemas import (
    ParkingLayoutResponse,
    ParkingLayoutUpdateRequest,
    ParkingSlotOccupant,
    ParkingSlotPatchRequest,
    ParkingSlotResponse,
    ParkingSummaryResponse,
    ParkingTypeSummary,
)
from app.security import require_admin, require_guard_or_admin
from app.services import normalize_plate, verify_plate

router = APIRouter(prefix="/api/parking", tags=["Parking Map"])


def get_or_create_layout(db: Session) -> ParkingLayout:
    """Return the single ParkingLayout configuration row, creating a default 4x8 row if missing."""
    layout = db.query(ParkingLayout).order_by(ParkingLayout.id.asc()).first()
    if layout is None:
        layout = ParkingLayout(grid_rows=4, grid_cols=8, updated_at=datetime.now(timezone.utc))
        db.add(layout)
        db.commit()
        db.refresh(layout)
    return layout


def _build_slot_response(slot: ParkingSlot) -> ParkingSlotResponse:
    """Serialize a ParkingSlot ORM object along with current occupant info (if occupied)."""
    occupant = None
    if slot.status == "OCCUPIED" and slot.current_log is not None:
        log = slot.current_log
        entry_time = log.timestamp
        # SQLite may return naive datetimes even on timezone-aware columns; normalize to UTC.
        if entry_time.tzinfo is None:
            entry_time = entry_time.replace(tzinfo=timezone.utc)
        now_utc = datetime.now(timezone.utc)
        duration_minutes = max(0, int((now_utc - entry_time).total_seconds() // 60))
        vehicle = log.vehicle
        occupant = ParkingSlotOccupant(
            log_id=log.id,
            plate_number=log.detected_number,
            owner_name=vehicle.owner_name if vehicle else None,
            flat_number=vehicle.flat_number if vehicle else None,
            vehicle_type=vehicle.vehicle_type if vehicle else slot.slot_type,
            entry_time=entry_time,
            duration_minutes=duration_minutes,
            is_registered=vehicle is not None,
        )

    return ParkingSlotResponse(
        id=slot.id,
        label=slot.label,
        row=slot.row,
        col=slot.col,
        slot_type=slot.slot_type,
        status=slot.status,
        current_log_id=slot.current_log_id,
        is_active=bool(slot.is_active),
        occupant=occupant,
    )


@router.get("/layout", response_model=ParkingLayoutResponse)
def get_parking_layout(
    db: Session = Depends(get_db),
    _: User = Depends(require_guard_or_admin),
):
    """Fetch the current parking grid dimensions (Admin and Security Guard)."""
    return get_or_create_layout(db)


@router.put("/layout", response_model=ParkingLayoutResponse)
def update_parking_layout(
    payload: ParkingLayoutUpdateRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """
    Create or update the parking grid layout and slot definitions (Admin only).

    - Preserves existing slots (including their OCCUPIED status and occupant) during resize.
    - Removes slots that fall outside the new grid bounds or are no longer listed.
    - Returns HTTP 409 warning if any OCCUPIED slot would be removed/disabled, unless
      `confirm_remove_occupied=true` is passed.
    """
    seen_coords: set[Tuple[int, int]] = set()
    incoming_by_coord: Dict[Tuple[int, int], object] = {}

    for item in payload.slots:
        if item.row >= payload.grid_rows or item.col >= payload.grid_cols:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Slot '{item.label}' at ({item.row + 1}, {item.col + 1}) is outside "
                    f"the {payload.grid_rows}x{payload.grid_cols} grid."
                ),
            )
        coord = (item.row, item.col)
        if coord in seen_coords:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Duplicate slot position at row {item.row + 1}, col {item.col + 1}.",
            )
        seen_coords.add(coord)
        incoming_by_coord[coord] = item

    existing_slots = db.query(ParkingSlot).all()
    existing_by_coord: Dict[Tuple[int, int], ParkingSlot] = {
        (slot.row, slot.col): slot for slot in existing_slots
    }

    # Check if any occupied slot would be deleted or marked inactive.
    occupied_affected: List[str] = []
    for coord, slot in existing_by_coord.items():
        if slot.status != "OCCUPIED":
            continue
        out_of_bounds = coord[0] >= payload.grid_rows or coord[1] >= payload.grid_cols
        incoming = incoming_by_coord.get(coord)
        removed_or_disabled = incoming is None or not incoming.is_active
        if out_of_bounds or removed_or_disabled:
            occupied_affected.append(slot.label)

    if occupied_affected and not payload.confirm_remove_occupied:
        labels_str = ", ".join(sorted(occupied_affected))
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": (
                    f"Cannot remove or disable occupied slot(s): {labels_str}. "
                    "Free them first or confirm removal."
                ),
                "occupied_slots": sorted(occupied_affected),
            },
        )

    # Update the single ParkingLayout row.
    layout = get_or_create_layout(db)
    layout.grid_rows = payload.grid_rows
    layout.grid_cols = payload.grid_cols
    layout.updated_at = datetime.now(timezone.utc)

    # Remove slots that are no longer present in the submitted layout (or out of bounds).
    for coord, slot in existing_by_coord.items():
        if coord not in incoming_by_coord:
            db.delete(slot)

    # Update existing slots in-place (preserving status/current_log_id) and insert new ones.
    for coord, item in incoming_by_coord.items():
        label = item.label.strip().upper()
        if not label:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Slot label at row {coord[0] + 1}, col {coord[1] + 1} cannot be empty.",
            )

        existing = existing_by_coord.get(coord)
        if existing is not None:
            existing.label = label
            existing.slot_type = item.slot_type
            existing.is_active = bool(item.is_active)
            if not item.is_active:
                existing.status = "AVAILABLE"
                existing.current_log_id = None
        else:
            db.add(
                ParkingSlot(
                    label=label,
                    row=item.row,
                    col=item.col,
                    slot_type=item.slot_type,
                    status="AVAILABLE",
                    current_log_id=None,
                    is_active=bool(item.is_active),
                )
            )

    db.commit()
    db.refresh(layout)
    return layout


@router.get("/slots", response_model=List[ParkingSlotResponse])
def list_parking_slots(
    db: Session = Depends(get_db),
    _: User = Depends(require_guard_or_admin),
):
    """Return all parking slots ordered by grid row/col with active occupant details."""
    slots = (
        db.query(ParkingSlot)
        .options(joinedload(ParkingSlot.current_log).joinedload(VehicleLog.vehicle))
        .order_by(ParkingSlot.row.asc(), ParkingSlot.col.asc(), ParkingSlot.id.asc())
        .all()
    )
    return [_build_slot_response(slot) for slot in slots]


@router.patch("/slots/{slot_id}", response_model=ParkingSlotResponse)
def update_parking_slot(
    slot_id: int,
    payload: ParkingSlotPatchRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_guard_or_admin),
):
    """
    Manually assign a vehicle to an available slot or free an occupied slot (Guard/Admin).

    Allows guards to handle unregistered visitors or manual gate corrections directly from the map.
    """
    slot = (
        db.query(ParkingSlot)
        .options(joinedload(ParkingSlot.current_log).joinedload(VehicleLog.vehicle))
        .filter(ParkingSlot.id == slot_id)
        .first()
    )
    if slot is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Parking slot not found.")

    if payload.slot_type is not None:
        if current_user.role != "admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only Admin can change a slot's vehicle type.",
            )
        slot.slot_type = payload.slot_type

    if payload.action == "FREE":
        slot.status = "AVAILABLE"
        slot.current_log_id = None
        db.commit()
        db.refresh(slot)
        return _build_slot_response(slot)

    # action == "ASSIGN"
    if not slot.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Slot '{slot.label}' is disabled and cannot be assigned.",
        )
    if slot.status == "OCCUPIED":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Slot '{slot.label}' is already occupied. Free it first.",
        )

    normalized = normalize_plate(payload.plate_number or "")
    if len(normalized) < 4:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a valid plate number (at least 4 alphanumeric characters).",
        )

    # Prevent duplicate assignment of the same plate to multiple occupied slots.
    duplicate_slot = (
        db.query(ParkingSlot)
        .join(VehicleLog, ParkingSlot.current_log_id == VehicleLog.id)
        .filter(
            ParkingSlot.status == "OCCUPIED",
            VehicleLog.detected_number == normalized,
        )
        .first()
    )
    if duplicate_slot is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Vehicle '{normalized}' is already parked in slot '{duplicate_slot.label}'.",
        )

    matched_vehicle = verify_plate(db, normalized)
    log_entry = VehicleLog(
        vehicle_id=matched_vehicle.id if matched_vehicle is not None else None,
        detected_number=normalized,
        timestamp=datetime.now(timezone.utc),
        type="ENTRY",
        confidence=1.0,
    )
    db.add(log_entry)
    db.flush()

    slot.status = "OCCUPIED"
    slot.current_log_id = log_entry.id
    db.commit()

    slot = (
        db.query(ParkingSlot)
        .options(joinedload(ParkingSlot.current_log).joinedload(VehicleLog.vehicle))
        .filter(ParkingSlot.id == slot_id)
        .first()
    )
    return _build_slot_response(slot)


@router.get("/summary", response_model=ParkingSummaryResponse)
def get_parking_summary(
    db: Session = Depends(get_db),
    _: User = Depends(require_guard_or_admin),
):
    """Return total / available / occupied counters grouped by TWO_WHEELER and FOUR_WHEELER."""
    layout = get_or_create_layout(db)
    active_slots = db.query(ParkingSlot).filter(ParkingSlot.is_active.is_(True)).all()

    def count_for(slot_type: str) -> ParkingTypeSummary:
        subset = [s for s in active_slots if s.slot_type == slot_type]
        occupied = sum(1 for s in subset if s.status == "OCCUPIED")
        available = len(subset) - occupied
        return ParkingTypeSummary(total=len(subset), available=available, occupied=occupied)

    two = count_for("TWO_WHEELER")
    four = count_for("FOUR_WHEELER")

    return ParkingSummaryResponse(
        grid_rows=layout.grid_rows,
        grid_cols=layout.grid_cols,
        two_wheeler=two,
        four_wheeler=four,
        total_active=two.total + four.total,
        total_available=two.available + four.available,
        total_occupied=two.occupied + four.occupied,
    )
