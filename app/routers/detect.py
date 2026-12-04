"""Router for uploading a vehicle image, running ANPR, and serving the last captured plate."""

import json
from typing import Literal

import numpy as np
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from anpr.pipeline import (
    LAST_PLATE_IMAGE_PATH,
    LAST_PLATE_META_PATH,
    ANPRPipeline,
    get_pipeline,
)
from app.database import get_db
from app.models import User
from app.security import require_guard_or_admin

router = APIRouter(tags=["ANPR Detection"])


def decode_image_bytes(image_bytes: bytes):
    """Decode raw uploaded image bytes into an OpenCV BGR array."""
    if not image_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )

    try:
        import cv2
    except ImportError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="OpenCV is not installed on the server.",
        ) from exc

    np_buffer = np.frombuffer(image_bytes, dtype=np.uint8)
    frame = cv2.imdecode(np_buffer, cv2.IMREAD_COLOR)
    if frame is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid image file. Please upload a valid JPG or PNG image.",
        )
    return frame


@router.post("/detect")
async def detect_plate_from_image(
    request: Request,
    file: UploadFile = File(...),
    gate_type: Literal["AUTO", "ENTRY", "EXIT"] = Query(
        default="AUTO",
        description="Gate camera mode: AUTO (toggles by last log), ENTRY, or EXIT.",
    ),
    db: Session = Depends(get_db),
    _: User = Depends(require_guard_or_admin),
):
    """Upload a vehicle photo, run detection + OCR + DB verification, and log the result."""
    image_bytes = await file.read()
    frame = decode_image_bytes(image_bytes)
    try:
        override = request.app.dependency_overrides.get(get_pipeline)
        pipeline: ANPRPipeline = override() if override is not None else get_pipeline()
        return pipeline.process_frame(frame=frame, db=db, gate_type=gate_type)
    except ImportError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc


@router.get("/last-plate")
def get_last_plate_metadata(_: User = Depends(require_guard_or_admin)):
    """Return metadata and image URL for the last detected plate crop, if available."""
    if not LAST_PLATE_IMAGE_PATH.is_file():
        return {"available": False, "image_url": None}

    meta = {}
    if LAST_PLATE_META_PATH.is_file():
        try:
            meta = json.loads(LAST_PLATE_META_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = {}

    return {
        "available": True,
        "image_url": "/last-plate-image",
        "plate_number": meta.get("plate_number"),
        "confidence": meta.get("confidence"),
        "registered": meta.get("registered"),
        "captured_at": meta.get("captured_at"),
    }


@router.get("/last-plate-image")
def get_last_plate_image():
    """Serve the most recent cropped license plate image without browser caching."""
    if not LAST_PLATE_IMAGE_PATH.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No plate image has been captured yet.",
        )
    return FileResponse(
        path=str(LAST_PLATE_IMAGE_PATH),
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store"},
    )
