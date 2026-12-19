"""Interactive gate demo simulator router (uses the real verification, logging, and alert services)."""

import json
import random
from datetime import datetime, timedelta, timezone
from typing import Literal

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from anpr.pipeline import (
    CAPTURES_DIR,
    LAST_PLATE_IMAGE_PATH,
    LAST_PLATE_META_PATH,
)
from app.database import get_db
from app.models import Alert, User, Vehicle, VehicleLog
from app.security import require_guard_or_admin
from app.services import log_vehicle, normalize_plate, verify_plate

router = APIRouter(prefix="/demo", tags=["Demo Simulator"])


class SimulateScanRequest(BaseModel):
    plate_number: str = Field(..., min_length=4, max_length=20)
    gate_type: Literal["AUTO", "ENTRY", "EXIT"] = "AUTO"
    confidence: float = Field(default=0.96, ge=0.5, le=1.0)


def _render_plate_image(plate_number: str, registered: bool):
    """Generate a realistic Indian HSRP-style plate crop image for the dashboard viewfinder."""
    import cv2

    width, height = 520, 128
    # Crisp white plate background with subtle dark border
    img = np.full((height, width, 3), (248, 250, 252), dtype=np.uint8)
    border_color = (22, 163, 74) if registered else (38, 38, 220)  # BGR
    cv2.rectangle(img, (3, 3), (width - 4, height - 4), (30, 35, 50), 4)
    cv2.rectangle(img, (9, 9), (width - 10, height - 10), border_color, 2)

    # Left blue IND band
    cv2.rectangle(img, (10, 10), (74, height - 11), (185, 78, 29), -1)
    cv2.circle(img, (42, 42), 14, (220, 220, 220), 2)
    cv2.putText(img, "IND", (20, 95), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (255, 255, 255), 2, cv2.LINE_AA)

    # Format plate spacing cleanly for readability (e.g. MH 12 AB 1234)
    display_text = plate_number
    if len(plate_number) == 10:
        display_text = f"{plate_number[:2]} {plate_number[2:4]} {plate_number[4:6]} {plate_number[6:]}"
    elif len(plate_number) == 9:
        display_text = f"{plate_number[:2]} {plate_number[2:4]} {plate_number[4:5]} {plate_number[5:]}"

    font = cv2.FONT_HERSHEY_DUPLEX
    font_scale = 1.65 if len(display_text) <= 13 else 1.35
    thickness = 4
    text_size, _ = cv2.getTextSize(display_text, font, font_scale, thickness)
    text_x = 84 + max(0, (width - 96 - text_size[0]) // 2)
    text_y = (height + text_size[1]) // 2 - 2

    cv2.putText(img, display_text, (text_x, text_y), font, font_scale, (18, 22, 34), thickness, cv2.LINE_AA)
    return img


def _save_simulated_capture(plate_number: str, confidence: float, registered: bool) -> None:
    """Save the rendered plate image and metadata to data/captures/last_plate.*."""
    try:
        import cv2
    except ImportError:
        return

    CAPTURES_DIR.mkdir(parents=True, exist_ok=True)
    plate_img = _render_plate_image(plate_number, registered=registered)
    cv2.imwrite(str(LAST_PLATE_IMAGE_PATH), plate_img)
    meta = {
        "plate_number": plate_number,
        "confidence": round(float(confidence), 4),
        "registered": bool(registered),
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }
    LAST_PLATE_META_PATH.write_text(json.dumps(meta), encoding="utf-8")


@router.post("/simulate")
def simulate_gate_scan(
    payload: SimulateScanRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_guard_or_admin),
):
    """Simulate one camera detection through the real verify_plate + log_vehicle pipeline."""
    normalized = normalize_plate(payload.plate_number)
    if len(normalized) < 4:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Plate number must have at least 4 alphanumeric characters.",
        )

    vehicle = verify_plate(db, normalized)
    log_entry = log_vehicle(
        db=db,
        number=normalized,
        vehicle=vehicle,
        movement_type=payload.gate_type,
        confidence=payload.confidence,
        cooldown_seconds=0,
    )
    if log_entry is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Could not record simulated log.",
        )

    registered = vehicle is not None
    _save_simulated_capture(normalized, payload.confidence, registered=registered)

    return {
        "detected": True,
        "simulated": True,
        "plate_number": normalized,
        "confidence": round(float(payload.confidence), 4),
        "movement_type": log_entry.type,
        "registered": registered,
        "alert_created": not registered,
        "owner_name": vehicle.owner_name if vehicle else None,
        "flat_number": vehicle.flat_number if vehicle else None,
        "log_id": log_entry.id,
    }


@router.post("/seed")
def seed_demo_activity(
    db: Session = Depends(get_db),
    _: User = Depends(require_guard_or_admin),
):
    """Populate realistic sample gate logs and alerts across today for live chart demos."""
    vehicles = db.query(Vehicle).all()
    reg_map = {v.reg_number: v for v in vehicles}

    now = datetime.now(timezone.utc)
    # Build sample movements spaced across recent hours today (never future timestamps)
    samples = [
        (300, "MH12AB1234", "ENTRY", 0.96),
        (255, "DL01CA9988", "ENTRY", 0.94),
        (210, "KA03MG4567", "ENTRY", 0.95),
        (170, "MH14XY9999", "ENTRY", 0.89),  # unregistered alert
        (135, "MH12AB1234", "EXIT", 0.97),
        (95, "DL01CA9988", "EXIT", 0.93),
        (60, "KA05ZZ1122", "ENTRY", 0.86),   # unregistered alert
        (35, "MH12AB1234", "ENTRY", 0.98),
        (12, "KA03MG4567", "EXIT", 0.92),
    ]

    created_logs = 0
    created_alerts = 0
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    for mins_ago, plate, move_type, conf in samples:
        ts = now - timedelta(minutes=mins_ago)
        if ts < today_start:
            ts = today_start + timedelta(minutes=max(1, random.randint(2, 40)))
        vehicle = reg_map.get(plate)
        row = VehicleLog(
            vehicle_id=vehicle.id if vehicle is not None else None,
            detected_number=plate,
            timestamp=ts,
            type=move_type,
            confidence=conf,
        )
        db.add(row)
        db.flush()
        created_logs += 1

        if vehicle is None:
            db.add(
                Alert(
                    log_id=row.id,
                    alert_type="UNREGISTERED",
                    alert_time=ts,
                    status="OPEN",
                )
            )
            created_alerts += 1

    db.commit()
    _save_simulated_capture("MH12AB1234", 0.98, registered=True)

    return {
        "created_logs": created_logs,
        "created_alerts": created_alerts,
        "message": f"Seeded {created_logs} sample gate logs and {created_alerts} alerts.",
    }
