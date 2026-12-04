"""Business-logic services for plate verification, entry/exit logging, and alerts."""

import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models import Alert, Vehicle, VehicleLog

COOLDOWN_SECONDS = 45


def normalize_plate(number: str) -> str:
    """Uppercase and strip spaces/special characters from a plate string."""
    if not number:
        return ""
    return re.sub(r"[^A-Z0-9]", "", number.upper())


def levenshtein_distance(a: str, b: str) -> int:
    """Compute edit distance (insertions, deletions, substitutions) between two strings."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)

    # Dynamic programming over the shorter string to keep memory O(min(m, n)).
    if len(a) < len(b):
        a, b = b, a

    previous_row = list(range(len(b) + 1))
    for i, char_a in enumerate(a, start=1):
        current_row = [i]
        for j, char_b in enumerate(b, start=1):
            insert_cost = current_row[j - 1] + 1
            delete_cost = previous_row[j] + 1
            replace_cost = previous_row[j - 1] + (0 if char_a == char_b else 1)
            current_row.append(min(insert_cost, delete_cost, replace_cost))
        previous_row = current_row

    return previous_row[-1]


def verify_plate(db: Session, number: str) -> Optional[Vehicle]:
    """
    Check whether a detected plate belongs to a registered society vehicle.

    1. Try exact match on Vehicle.reg_number.
    2. Fall back to fuzzy match (Levenshtein distance <= 1) to tolerate 1-char OCR slips.
    Returns the matching Vehicle or None if unregistered.
    """
    normalized = normalize_plate(number)
    if not normalized:
        return None

    # Step 1: Exact database lookup
    exact_match = db.query(Vehicle).filter(Vehicle.reg_number == normalized).first()
    if exact_match is not None:
        return exact_match

    # Step 2: Fuzzy match with Levenshtein distance <= 1
    for vehicle in db.query(Vehicle).all():
        candidate = normalize_plate(vehicle.reg_number)
        if abs(len(candidate) - len(normalized)) > 1:
            continue
        if levenshtein_distance(normalized, candidate) <= 1:
            return vehicle

    return None


def _get_last_log(
    db: Session,
    normalized_number: str,
    vehicle: Optional[Vehicle] = None,
) -> Optional[VehicleLog]:
    """Fetch the most recent VehicleLog for a vehicle or detected plate number."""
    query = db.query(VehicleLog)
    if vehicle is not None:
        query = query.filter(
            or_(
                VehicleLog.vehicle_id == vehicle.id,
                VehicleLog.detected_number == normalized_number,
            )
        )
    else:
        query = query.filter(VehicleLog.detected_number == normalized_number)

    return query.order_by(VehicleLog.timestamp.desc(), VehicleLog.id.desc()).first()


def determine_movement_type(
    db: Session,
    number: str,
    vehicle: Optional[Vehicle] = None,
    camera_mode: Optional[str] = None,
) -> str:
    """
    Decide whether a detection is 'ENTRY' or 'EXIT'.

    - If camera_mode is explicitly 'ENTRY' or 'EXIT', use that configured mode.
    - Otherwise (None or 'AUTO'), toggle based on the vehicle's last logged movement.
    """
    if camera_mode:
        mode = camera_mode.strip().upper()
        if mode in ("ENTRY", "EXIT"):
            return mode

    normalized = normalize_plate(number)
    last_log = _get_last_log(db, normalized, vehicle=vehicle)
    if last_log is not None and last_log.type == "ENTRY":
        return "EXIT"
    return "ENTRY"


def _is_within_cooldown(
    last_log: Optional[VehicleLog],
    cooldown_seconds: int,
    now: Optional[datetime] = None,
) -> bool:
    """Return True if `last_log` was recorded within `cooldown_seconds` of `now`."""
    if last_log is None or last_log.timestamp is None or cooldown_seconds <= 0:
        return False

    current_time = now or datetime.now(timezone.utc)
    last_time = last_log.timestamp
    # SQLite returns naive datetimes even for timezone=True columns; normalize to UTC.
    if last_time.tzinfo is None:
        last_time = last_time.replace(tzinfo=timezone.utc)

    return (current_time - last_time) < timedelta(seconds=cooldown_seconds)


def log_vehicle(
    db: Session,
    number: str,
    vehicle: Optional[Vehicle],
    movement_type: Optional[str] = None,
    confidence: float = 0.0,
    cooldown_seconds: int = COOLDOWN_SECONDS,
) -> Optional[VehicleLog]:
    """
    Save a VehicleLog entry and raise an Alert ('UNREGISTERED') if vehicle is None.

    Applies a 45-second cooldown per plate so the same stationary car is not logged
    repeatedly across consecutive camera frames. Returns the saved VehicleLog, or None
    if ignored due to cooldown.
    """
    normalized = normalize_plate(number)
    if not normalized:
        return None

    last_log = _get_last_log(db, normalized, vehicle=vehicle)
    if _is_within_cooldown(last_log, cooldown_seconds=cooldown_seconds):
        return None

    resolved_type = determine_movement_type(
        db,
        normalized,
        vehicle=vehicle,
        camera_mode=movement_type,
    )

    log_entry = VehicleLog(
        vehicle_id=vehicle.id if vehicle is not None else None,
        detected_number=normalized,
        timestamp=datetime.now(timezone.utc),
        type=resolved_type,
        confidence=float(confidence),
    )
    db.add(log_entry)
    db.flush()  # Populate log_entry.id before creating the Alert if needed.

    if vehicle is None:
        alert = Alert(
            log_id=log_entry.id,
            alert_type="UNREGISTERED",
            alert_time=log_entry.timestamp,
            status="OPEN",
        )
        db.add(alert)

    db.commit()
    db.refresh(log_entry)
    return log_entry
