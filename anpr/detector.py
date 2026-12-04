"""YOLOv8 license plate detector module."""

import logging
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

logger = logging.getLogger(__name__)

# Type alias for a bounding box: (x1, y1, x2, y2) in pixel coordinates.
BBox = Tuple[int, int, int, int]


class PlateDetector:
    """Detects vehicle number plates in an image frame using Ultralytics YOLOv8."""

    def __init__(
        self,
        model_path: str = "models/plate.pt",
        fallback_model_path: str = "yolov8n.pt",
        confidence_threshold: float = 0.4,
        imgsz: int = 640,
        device: str = "cpu",
    ):
        """
        Initialize the YOLOv8 detector.

        Tries to load custom plate weights from `model_path` (default: 'models/plate.pt').
        If that file is missing, falls back to pretrained 'yolov8n.pt' with a warning.
        """
        self.requested_model_path = model_path
        self.fallback_model_path = fallback_model_path
        self.confidence_threshold = confidence_threshold
        self.imgsz = imgsz
        self.device = device
        self.using_fallback = False

        self.active_model_path = self._resolve_weights_path(model_path, fallback_model_path)
        self.model = self._load_yolo_model(self.active_model_path)

    def _resolve_weights_path(self, model_path: str, fallback_model_path: str) -> str:
        """Return custom weights path if present, otherwise warn and use fallback weights."""
        if Path(model_path).is_file():
            return model_path

        self.using_fallback = True
        message = (
            f"Plate weights '{model_path}' not found. Falling back to '{fallback_model_path}'. "
            "Note: 'yolov8n.pt' is general COCO weights; run train_plate.py to train 'models/plate.pt' "
            "for dedicated license plate detection."
        )
        warnings.warn(message, UserWarning, stacklevel=2)
        logger.warning(message)
        return fallback_model_path

    @staticmethod
    def _load_yolo_model(weights_path: str) -> Any:
        """Load the Ultralytics YOLO model from disk (or auto-download yolov8n.pt)."""
        try:
            from ultralytics import YOLO
        except ImportError as exc:
            raise ImportError(
                "Ultralytics is required for PlateDetector. Install it with: pip install ultralytics"
            ) from exc

        return YOLO(weights_path)

    def detect(self, frame) -> List[Dict[str, Any]]:
        """
        Run YOLOv8 inference on a BGR OpenCV frame.

        Returns a list of detections sorted by confidence (highest first), where each item is:
            {
                "bbox": (x1, y1, x2, y2),
                "confidence": float,
                "class_id": int,
                "class_name": str,
            }
        """
        if frame is None or getattr(frame, "size", 0) == 0:
            return []

        results = self.model.predict(
            source=frame,
            conf=self.confidence_threshold,
            imgsz=self.imgsz,
            device=self.device,
            verbose=False,
        )

        if not results:
            return []

        result = results[0]
        boxes = getattr(result, "boxes", None)
        if boxes is None or len(boxes) == 0:
            return []

        names = getattr(result, "names", {}) or {}
        detections: List[Dict[str, Any]] = []

        for box in boxes:
            # xyxy returns tensor/array of shape (1, 4) -> [x1, y1, x2, y2]
            coords = box.xyxy[0].tolist()
            x1, y1, x2, y2 = (int(round(v)) for v in coords[:4])
            conf = float(box.conf[0].item()) if hasattr(box.conf[0], "item") else float(box.conf[0])
            cls_id = int(box.cls[0].item()) if hasattr(box.cls[0], "item") else int(box.cls[0])
            class_name = str(names.get(cls_id, cls_id)) if isinstance(names, dict) else str(cls_id)

            detections.append(
                {
                    "bbox": (x1, y1, x2, y2),
                    "confidence": round(conf, 4),
                    "class_id": cls_id,
                    "class_name": class_name,
                }
            )

        # Sort highest confidence first so downstream OCR can prioritize the best plate box.
        detections.sort(key=lambda item: item["confidence"], reverse=True)
        return detections

    @staticmethod
    def crop_plate(
        frame,
        box: Union[Dict[str, Any], Sequence[int]],
        padding: int = 10,
    ) -> Optional[Any]:
        """
        Crop a detected plate region from `frame` with optional pixel padding.

        `box` can be either a detection dict returned by `detect()` or a (x1, y1, x2, y2) sequence.
        Coordinates are clamped safely within the frame dimensions.
        """
        if frame is None or getattr(frame, "size", 0) == 0:
            return None

        if isinstance(box, dict):
            coords = box.get("bbox")
            if coords is None or len(coords) < 4:
                return None
        elif len(box) >= 4:
            coords = box[:4]
        else:
            return None

        height, width = frame.shape[:2]
        x1, y1, x2, y2 = (int(v) for v in coords[:4])
        pad = max(0, int(padding))

        # Expand box by `padding` pixels while staying inside image boundaries.
        px1 = max(0, x1 - pad)
        py1 = max(0, y1 - pad)
        px2 = min(width, x2 + pad)
        py2 = min(height, y2 + pad)

        if px2 <= px1 or py2 <= py1:
            return None

        return frame[py1:py2, px1:px2].copy()
