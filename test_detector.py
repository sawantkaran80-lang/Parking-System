"""
Standalone script to run PlateDetector on an image file or live webcam feed.

Examples:
    python test_detector.py --source 0
    python test_detector.py --source data/sample_car.jpg --save data/detected.jpg
"""

import argparse
from pathlib import Path
from typing import Any, Dict, List

import cv2

from anpr.detector import PlateDetector


def draw_detections(frame, detections: List[Dict[str, Any]]):
    """Draw bounding boxes and confidence labels onto a copy of the frame."""
    annotated = frame.copy()
    for det in detections:
        x1, y1, x2, y2 = det["bbox"]
        conf = det["confidence"]
        label = det.get("class_name", "plate")

        # Draw green bounding box around detected region.
        cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 220, 0), 2)

        text = f"{label} {conf:.2f}"
        text_y = max(20, y1 - 8)
        cv2.putText(
            annotated,
            text,
            (x1, text_y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.6,
            (0, 220, 0),
            2,
            cv2.LINE_AA,
        )
    return annotated


def run_on_image(
    detector: PlateDetector,
    image_path: str,
    padding: int,
    save_path: str | None,
    no_show: bool,
) -> None:
    """Load an image, detect plates, draw boxes, and optionally save/display."""
    frame = cv2.imread(image_path)
    if frame is None:
        raise FileNotFoundError(f"Could not read image at: {image_path}")

    detections = detector.detect(frame)
    print(f"Found {len(detections)} detection(s) in '{image_path}':")
    for idx, det in enumerate(detections, start=1):
        crop = detector.crop_plate(frame, det, padding=padding)
        crop_shape = crop.shape if crop is not None else None
        print(
            f"  [{idx}] bbox={det['bbox']} conf={det['confidence']:.2f} "
            f"label={det['class_name']} crop_shape={crop_shape}"
        )

    annotated = draw_detections(frame, detections)

    if save_path:
        Path(save_path).parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(save_path, annotated)
        print(f"Saved annotated image to: {save_path}")

    if not no_show:
        cv2.imshow("Plate Detector (Press any key to close)", annotated)
        cv2.waitKey(0)
        cv2.destroyAllWindows()


def run_on_webcam(
    detector: PlateDetector,
    camera_index: int,
    no_show: bool,
) -> None:
    """Open webcam stream, detect plates frame-by-frame, and draw live boxes."""
    cap = cv2.VideoCapture(camera_index)
    if not cap.isOpened():
        raise RuntimeError(f"Could not open webcam index {camera_index}.")

    print(f"Webcam {camera_index} opened. Press 'q' or 'Esc' in the window to quit.")
    try:
        while True:
            ret, frame = cap.read()
            if not ret:
                print("Failed to read frame from webcam. Stopping.")
                break

            detections = detector.detect(frame)
            annotated = draw_detections(frame, detections)

            if no_show:
                print(f"Frame detections: {len(detections)}")
                break

            cv2.imshow("Plate Detector - Webcam (Press Q to quit)", annotated)
            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27):  # 'q' or Esc
                break
    finally:
        cap.release()
        cv2.destroyAllWindows()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Test YOLOv8 PlateDetector on image or webcam.")
    parser.add_argument(
        "--source",
        default="0",
        help="Image file path or webcam index (default: 0).",
    )
    parser.add_argument(
        "--weights",
        default="models/plate.pt",
        help="Path to YOLO weights (default: models/plate.pt, falls back to yolov8n.pt).",
    )
    parser.add_argument(
        "--conf",
        type=float,
        default=0.4,
        help="Confidence threshold between 0 and 1 (default: 0.4).",
    )
    parser.add_argument(
        "--padding",
        type=int,
        default=10,
        help="Padding in pixels around cropped plate box (default: 10).",
    )
    parser.add_argument(
        "--save",
        default=None,
        help="Optional output path to save the annotated image.",
    )
    parser.add_argument(
        "--no-show",
        action="store_true",
        help="Disable OpenCV preview window (useful in headless environments).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    detector = PlateDetector(
        model_path=args.weights,
        confidence_threshold=args.conf,
    )

    if args.source.isdigit():
        run_on_webcam(detector, int(args.source), no_show=args.no_show)
    else:
        run_on_image(
            detector,
            image_path=args.source,
            padding=args.padding,
            save_path=args.save,
            no_show=args.no_show,
        )


if __name__ == "__main__":
    main()
