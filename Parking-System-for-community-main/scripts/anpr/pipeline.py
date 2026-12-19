"""End-to-end ANPR pipeline, majority-vote smoothing, and live camera loop."""

import argparse
import json
from collections import Counter, deque
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Deque, Dict, Optional, Tuple, Union

from sqlalchemy.orm import Session

from anpr.detector import PlateDetector
from anpr.ocr import PlateOCR
from app.database import SessionLocal, init_db, seed_initial_data
from app.services import log_vehicle, verify_plate

CAPTURES_DIR = Path(__file__).resolve().parent.parent / "data" / "captures"
LAST_PLATE_IMAGE_PATH = CAPTURES_DIR / "last_plate.jpg"
LAST_PLATE_META_PATH = CAPTURES_DIR / "last_plate.json"


class PlateVoteBuffer:
    """
    Smooth noisy frame-by-frame OCR outputs using majority voting over the last 5 reads.

    A plate number is confirmed only once at least `min_votes` (default: 3 out of 5)
    reads agree on the same text.
    """

    def __init__(self, window_size: int = 5, min_votes: int = 3):
        if min_votes < 1 or min_votes > window_size:
            raise ValueError("min_votes must be between 1 and window_size.")
        self.window_size = window_size
        self.min_votes = min_votes
        self._reads: Deque[Tuple[str, float]] = deque(maxlen=window_size)

    def add(self, plate_text: str, confidence: float = 0.0) -> Optional[Tuple[str, float]]:
        """
        Record one OCR read and return (confirmed_plate, avg_confidence) if majority reached.

        Returns None until `min_votes` reads in the sliding window match.
        """
        if not plate_text:
            return None

        self._reads.append((plate_text, float(confidence)))
        counts = Counter(text for text, _ in self._reads)
        top_plate, top_count = counts.most_common(1)[0]

        if top_count < self.min_votes:
            return None

        matching_confs = [conf for text, conf in self._reads if text == top_plate]
        avg_conf = round(sum(matching_confs) / len(matching_confs), 4)
        return top_plate, avg_conf

    def clear(self) -> None:
        """Reset buffered reads (e.g., after a plate is confirmed and logged)."""
        self._reads.clear()


def save_last_plate_capture(
    plate_crop,
    plate_number: str,
    confidence: float,
    registered: bool,
    save_timestamped: bool = False,
) -> Optional[Path]:
    """
    Save the cropped plate image to data/captures/last_plate.jpg (for the dashboard)
    and optionally save a timestamped archive image in data/captures/.
    """
    if plate_crop is None or getattr(plate_crop, "size", 0) == 0:
        return None

    CAPTURES_DIR.mkdir(parents=True, exist_ok=True)
    try:
        import cv2
    except ImportError:
        return None

    saved_latest = bool(cv2.imwrite(str(LAST_PLATE_IMAGE_PATH), plate_crop))
    if not saved_latest:
        return None

    now = datetime.now(timezone.utc)
    meta = {
        "plate_number": plate_number,
        "confidence": round(float(confidence), 4),
        "registered": bool(registered),
        "captured_at": now.isoformat(),
    }
    LAST_PLATE_META_PATH.write_text(json.dumps(meta), encoding="utf-8")

    if save_timestamped:
        stamp = now.strftime("%Y%m%d_%H%M%S")
        archive_path = CAPTURES_DIR / f"{plate_number}_{stamp}.jpg"
        cv2.imwrite(str(archive_path), plate_crop)
        return archive_path

    return LAST_PLATE_IMAGE_PATH


class ANPRPipeline:
    """Connects plate detection, OCR reading, DB verification, and log/alert creation."""

    def __init__(
        self,
        detector: Optional[PlateDetector] = None,
        ocr: Optional[PlateOCR] = None,
    ):
        self.detector = detector or PlateDetector()
        self.ocr = ocr or PlateOCR()

    def process_frame(
        self,
        frame,
        db: Session,
        gate_type: Optional[str] = "AUTO",
    ) -> Dict[str, Any]:
        """
        Process a single BGR image frame through the full ANPR flow:
        1. Detect plate bounding boxes with YOLOv8
        2. Crop plate region and read/clean text with EasyOCR
        3. Verify cleaned number against registered vehicles (exact + fuzzy)
        4. Save VehicleLog (with 45s cooldown) and raise UNREGISTERED Alert if needed
        """
        detections = self.detector.detect(frame)
        using_fallback = getattr(self.detector, "using_fallback", False)

        # Pick the best OCR result across candidate boxes (preferring valid Indian format).
        best_candidate: Optional[Dict[str, Any]] = None
        for det in detections:
            crop = self.detector.crop_plate(frame, det)
            if crop is None:
                continue

            clean_text, ocr_conf, is_valid = self.ocr.read_plate(crop)
            if not clean_text:
                continue

            candidate = {
                "plate_number": clean_text,
                "confidence": ocr_conf if ocr_conf > 0 else det["confidence"],
                "is_valid_format": is_valid,
                "bbox": list(det["bbox"]),
                "crop": crop,
            }
            if is_valid:
                best_candidate = candidate
                break
            if best_candidate is None:
                best_candidate = candidate

        # If custom plate weights aren't trained yet (yolov8n.pt fallback) and no valid plate
        # was read from COCO boxes (e.g. close-up plate upload), try OCR on the full frame.
        if using_fallback and (best_candidate is None or not best_candidate["is_valid_format"]):
            full_text, full_conf, full_valid = self.ocr.read_plate(frame)
            if full_text and (best_candidate is None or full_valid):
                h, w = frame.shape[:2]
                best_candidate = {
                    "plate_number": full_text,
                    "confidence": full_conf,
                    "is_valid_format": full_valid,
                    "bbox": [0, 0, w, h],
                    "crop": frame,
                }

        if best_candidate is None:
            if not detections:
                return {
                    "detected": False,
                    "plate_number": None,
                    "is_valid_format": False,
                    "confidence": 0.0,
                    "bbox": None,
                    "registered": False,
                    "vehicle": None,
                    "log": None,
                    "alert_created": False,
                    "cooldown_skipped": False,
                    "plate_image_url": None,
                    "message": "No number plate detected in image.",
                }
            return {
                "detected": False,
                "plate_number": None,
                "is_valid_format": False,
                "confidence": 0.0,
                "bbox": list(detections[0]["bbox"]),
                "registered": False,
                "vehicle": None,
                "log": None,
                "alert_created": False,
                "cooldown_skipped": False,
                "plate_image_url": None,
                "message": "Plate region detected, but OCR could not read text.",
            }

        plate_number = best_candidate["plate_number"]
        confidence = best_candidate["confidence"]
        vehicle = verify_plate(db, plate_number)
        log_entry = log_vehicle(
            db=db,
            number=plate_number,
            vehicle=vehicle,
            movement_type=gate_type,
            confidence=confidence,
        )

        saved_path = save_last_plate_capture(
            best_candidate["crop"],
            plate_number=plate_number,
            confidence=confidence,
            registered=vehicle is not None,
            save_timestamped=log_entry is not None,
        )

        cooldown_skipped = log_entry is None
        alert_created = (vehicle is None) and (log_entry is not None)

        return {
            "detected": True,
            "plate_number": plate_number,
            "is_valid_format": best_candidate["is_valid_format"],
            "confidence": confidence,
            "bbox": best_candidate["bbox"],
            "registered": vehicle is not None,
            "vehicle": (
                {
                    "id": vehicle.id,
                    "reg_number": vehicle.reg_number,
                    "owner_name": vehicle.owner_name,
                    "contact": vehicle.contact,
                    "flat_number": vehicle.flat_number,
                }
                if vehicle is not None
                else None
            ),
            "log": (
                {
                    "id": log_entry.id,
                    "type": log_entry.type,
                    "timestamp": log_entry.timestamp.isoformat(),
                    "confidence": log_entry.confidence,
                }
                if log_entry is not None
                else None
            ),
            "alert_created": alert_created,
            "cooldown_skipped": cooldown_skipped,
            "plate_image_url": "/last-plate-image" if saved_path is not None else None,
            "message": (
                "Duplicate detection within 45s cooldown; skipped logging."
                if cooldown_skipped
                else "Processed successfully."
            ),
        }


@lru_cache(maxsize=1)
def get_pipeline() -> ANPRPipeline:
    """Lazily create and cache one ANPRPipeline instance for FastAPI endpoints."""
    return ANPRPipeline()


def _draw_preview_overlay(
    frame,
    overlay: Optional[Dict[str, Any]],
    mode: str,
    frame_idx: int,
):
    """Draw the latest bounding box, plate status, and HUD onto a preview frame."""
    import cv2

    annotated = frame.copy()
    cv2.putText(
        annotated,
        f"Society Gate ANPR | Mode: {mode} | Frame: {frame_idx} | Q: Quit",
        (12, 28),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.65,
        (255, 255, 255),
        2,
        cv2.LINE_AA,
    )

    if overlay and overlay.get("bbox"):
        x1, y1, x2, y2 = overlay["bbox"]
        registered = overlay.get("registered", False)
        color = (0, 200, 0) if registered else (0, 0, 230)
        cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)

        label = overlay.get("label", "")
        if label:
            text_y = max(54, y1 - 10)
            cv2.putText(
                annotated,
                label,
                (x1, text_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                color,
                2,
                cv2.LINE_AA,
            )
    return annotated


def run_camera(
    source: Union[int, str] = 0,
    mode: str = "AUTO",
    weights: str = "models/plate.pt",
    confidence: float = 0.4,
    show_preview: bool = True,
    max_frames: Optional[int] = None,
    pipeline: Optional[ANPRPipeline] = None,
    db_session_factory=SessionLocal,
) -> None:
    """
    Read frames from a webcam or video file, detect plates every 3rd frame,
    apply majority voting over the last 5 OCR reads, verify/log via DB services,
    save confirmed plate crops to data/captures/, and draw results on a preview window.
    """
    import cv2

    normalized_mode = mode.strip().upper()
    if normalized_mode not in ("ENTRY", "EXIT", "AUTO"):
        raise ValueError("mode must be 'entry', 'exit', or 'auto'.")

    # Ensure database tables and seed data exist before starting the camera loop.
    init_db()
    seed_db = db_session_factory()
    try:
        seed_initial_data(seed_db)
    finally:
        seed_db.close()

    active_pipeline = pipeline or ANPRPipeline(
        detector=PlateDetector(model_path=weights, confidence_threshold=confidence),
        ocr=PlateOCR(gpu=False),
    )
    voter = PlateVoteBuffer(window_size=5, min_votes=3)

    cap_source = int(source) if isinstance(source, str) and source.isdigit() else source
    cap = cv2.VideoCapture(cap_source)
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video source: {source}")

    print(f"Camera pipeline started (source={source}, mode={normalized_mode}). Press 'q' to quit.")
    frame_idx = 0
    last_overlay: Optional[Dict[str, Any]] = None

    try:
        while True:
            if max_frames is not None and frame_idx >= max_frames:
                break

            ret, frame = cap.read()
            if not ret or frame is None:
                break

            # Run YOLOv8 + EasyOCR every 3rd frame to keep CPU usage smooth on a normal laptop.
            if frame_idx % 3 == 0:
                detections = active_pipeline.detector.detect(frame)
                if detections:
                    top_det = detections[0]
                    crop = active_pipeline.detector.crop_plate(frame, top_det)
                    if crop is not None:
                        clean_text, ocr_conf, _ = active_pipeline.ocr.read_plate(crop)
                        if clean_text:
                            conf = ocr_conf if ocr_conf > 0 else top_det["confidence"]
                            confirmed = voter.add(clean_text, conf)

                            if confirmed is None:
                                # Show live candidate while waiting for majority vote.
                                last_overlay = {
                                    "bbox": top_det["bbox"],
                                    "registered": False,
                                    "label": f"Reading: {clean_text}...",
                                }
                            else:
                                confirmed_plate, avg_conf = confirmed
                                db = db_session_factory()
                                try:
                                    vehicle = verify_plate(db, confirmed_plate)
                                    log_entry = log_vehicle(
                                        db=db,
                                        number=confirmed_plate,
                                        vehicle=vehicle,
                                        movement_type=normalized_mode,
                                        confidence=avg_conf,
                                    )
                                    is_registered = vehicle is not None
                                    if vehicle is not None:
                                        status_text = (
                                            f"{confirmed_plate} | "
                                            f"{vehicle.flat_number} ({vehicle.owner_name})"
                                        )
                                    else:
                                        status_text = f"{confirmed_plate} | UNREGISTERED ALERT"
                                    logged_type = log_entry.type if log_entry is not None else None
                                finally:
                                    db.close()

                                save_last_plate_capture(
                                    crop,
                                    plate_number=confirmed_plate,
                                    confidence=avg_conf,
                                    registered=is_registered,
                                    save_timestamped=logged_type is not None,
                                )

                                if logged_type is not None:
                                    print(
                                        f"[LOGGED {logged_type}] {confirmed_plate} "
                                        f"(conf={avg_conf:.2f}, registered={is_registered})"
                                    )

                                last_overlay = {
                                    "bbox": top_det["bbox"],
                                    "registered": is_registered,
                                    "label": status_text,
                                }
                                voter.clear()

            if show_preview:
                annotated = _draw_preview_overlay(frame, last_overlay, normalized_mode, frame_idx)
                cv2.imshow("Society Gate ANPR - Live Camera", annotated)
                key = cv2.waitKey(1) & 0xFF
                if key in (ord("q"), 27):
                    break

            frame_idx += 1
    finally:
        cap.release()
        if show_preview:
            cv2.destroyAllWindows()


def _parse_cli_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run live Society Gate ANPR camera pipeline."
    )
    parser.add_argument(
        "--source",
        default="0",
        help="Webcam index (e.g. 0) or video file path (default: 0).",
    )
    parser.add_argument(
        "--mode",
        type=str.lower,
        choices=["entry", "exit", "auto"],
        default="auto",
        help="Gate camera mode: entry, exit, or auto (default: auto).",
    )
    parser.add_argument(
        "--weights",
        default="models/plate.pt",
        help="Path to YOLOv8 plate weights (default: models/plate.pt).",
    )
    parser.add_argument(
        "--conf",
        type=float,
        default=0.4,
        help="Detection confidence threshold (default: 0.4).",
    )
    parser.add_argument(
        "--no-preview",
        action="store_true",
        help="Disable OpenCV preview window.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_cli_args()
    run_camera(
        source=args.source,
        mode=args.mode,
        weights=args.weights,
        confidence=args.conf,
        show_preview=not args.no_preview,
    )
