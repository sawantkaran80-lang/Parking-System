"""
Evaluate ANPR detection and OCR accuracy over a labeled folder of test images.

Expected labels.csv format:
    filename,true_plate
    car1.jpg,MH12AB1234
    car2.jpg,DL01CA9988

Example usage:
    python -m tests.evaluate --images-dir data/test_images --labels data/test_images/labels.csv --output data/eval_results.csv
"""

import argparse
import csv
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from anpr.detector import PlateDetector
from anpr.ocr import PlateOCR
from app.services import levenshtein_distance, normalize_plate


def compute_char_accuracy(true_plate: str, predicted_plate: str) -> float:
    """
    Compute character-level accuracy in [0.0, 1.0] using Levenshtein edit distance.

    Formula: 1 - edit_distance(true, pred) / max(len(true), len(pred), 1)
    """
    true_norm = normalize_plate(true_plate)
    pred_norm = normalize_plate(predicted_plate)
    if not true_norm and not pred_norm:
        return 1.0
    max_len = max(len(true_norm), len(pred_norm), 1)
    distance = levenshtein_distance(true_norm, pred_norm)
    return round(max(0.0, 1.0 - (distance / max_len)), 4)


def _default_image_loader(image_path: Path):
    """Load an image file from disk using OpenCV."""
    try:
        import cv2
    except ImportError as exc:
        raise ImportError(
            "OpenCV is required to load evaluation images. Install it with: pip install opencv-python"
        ) from exc

    return cv2.imread(str(image_path))


def evaluate_dataset(
    images_dir: Path,
    labels_csv: Path,
    output_csv: Path,
    detector: Optional[PlateDetector] = None,
    ocr: Optional[PlateOCR] = None,
    image_loader: Optional[Callable[[Path], Any]] = None,
) -> Dict[str, Any]:
    """
    Run PlateDetector + PlateOCR on every image listed in `labels_csv`,
    compute accuracy/timing metrics, and save per-image results to `output_csv`.
    """
    if not labels_csv.is_file():
        raise FileNotFoundError(f"Labels CSV not found: {labels_csv}")

    active_detector = detector or PlateDetector()
    active_ocr = ocr or PlateOCR(gpu=False)
    load_image = image_loader or _default_image_loader

    rows: List[Dict[str, str]] = []
    with labels_csv.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            filename = (row.get("filename") or "").strip()
            true_plate = normalize_plate(row.get("true_plate") or "")
            if filename:
                rows.append({"filename": filename, "true_plate": true_plate})

    if not rows:
        raise ValueError(f"No labeled rows found in {labels_csv}.")

    results: List[Dict[str, Any]] = []
    detected_count = 0
    exact_matches = 0
    char_acc_sum = 0.0
    total_time_ms = 0.0

    for item in rows:
        filename = item["filename"]
        true_plate = item["true_plate"]
        image_path = images_dir / filename

        start_t = time.perf_counter()
        frame = load_image(image_path) if image_path.is_file() else None

        predicted_plate = ""
        confidence = 0.0
        detected = False
        status = "ok"

        if frame is None:
            status = "missing_or_unreadable_image"
        else:
            detections = active_detector.detect(frame)
            if not detections:
                status = "no_plate_detected"
            else:
                detected = True
                detected_count += 1
                # Pick first valid-format OCR read, or fall back to first non-empty read.
                best_pred = ""
                best_conf = 0.0
                for det in detections:
                    crop = active_detector.crop_plate(frame, det)
                    if crop is None:
                        continue
                    clean_text, ocr_conf, is_valid = active_ocr.read_plate(crop)
                    if clean_text and is_valid:
                        best_pred, best_conf = clean_text, ocr_conf
                        break
                    if clean_text and not best_pred:
                        best_pred, best_conf = clean_text, ocr_conf

                predicted_plate = normalize_plate(best_pred)
                confidence = round(float(best_conf), 4)
                if not predicted_plate:
                    status = "ocr_empty"

        elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 2)
        total_time_ms += elapsed_ms

        is_exact = bool(true_plate and predicted_plate == true_plate)
        if is_exact:
            exact_matches += 1

        char_acc = compute_char_accuracy(true_plate, predicted_plate)
        char_acc_sum += char_acc

        results.append(
            {
                "filename": filename,
                "true_plate": true_plate,
                "predicted_plate": predicted_plate,
                "detected": detected,
                "exact_match": is_exact,
                "char_accuracy": char_acc,
                "confidence": confidence,
                "time_ms": elapsed_ms,
                "status": status,
            }
        )

    total = len(results)
    detection_rate = round((detected_count / total) * 100.0, 2)
    exact_accuracy = round((exact_matches / total) * 100.0, 2)
    avg_char_accuracy = round((char_acc_sum / total) * 100.0, 2)
    avg_time_ms = round(total_time_ms / total, 2)

    output_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "filename",
        "true_plate",
        "predicted_plate",
        "detected",
        "exact_match",
        "char_accuracy",
        "confidence",
        "time_ms",
        "status",
    ]
    with output_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(results)

    summary = {
        "total_images": total,
        "detected_count": detected_count,
        "detection_rate_pct": detection_rate,
        "exact_matches": exact_matches,
        "exact_ocr_accuracy_pct": exact_accuracy,
        "char_level_accuracy_pct": avg_char_accuracy,
        "avg_time_ms": avg_time_ms,
        "output_csv": str(output_csv),
        "results": results,
    }
    return summary


def print_summary(summary: Dict[str, Any]) -> None:
    """Print evaluation metrics in a clear viva-ready report format."""
    print("\n=== ANPR Evaluation Summary ===")
    print(f"Total images           : {summary['total_images']}")
    print(f"Detection rate         : {summary['detection_rate_pct']:.2f}% ({summary['detected_count']}/{summary['total_images']})")
    print(f"Exact-match OCR acc.   : {summary['exact_ocr_accuracy_pct']:.2f}% ({summary['exact_matches']}/{summary['total_images']})")
    print(f"Character-level acc.   : {summary['char_level_accuracy_pct']:.2f}%")
    print(f"Avg. time per image    : {summary['avg_time_ms']:.2f} ms ({summary['avg_time_ms'] / 1000:.3f} s)")
    print(f"Results saved to       : {summary['output_csv']}\n")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evaluate ANPR detection & OCR accuracy.")
    parser.add_argument(
        "--images-dir",
        default="data/test_images",
        help="Folder containing test vehicle images (default: data/test_images).",
    )
    parser.add_argument(
        "--labels",
        default="data/test_images/labels.csv",
        help="CSV file with columns filename,true_plate (default: data/test_images/labels.csv).",
    )
    parser.add_argument(
        "--output",
        default="data/eval_results.csv",
        help="Output CSV path for per-image evaluation results (default: data/eval_results.csv).",
    )
    parser.add_argument(
        "--weights",
        default="models/plate.pt",
        help="Path to YOLOv8 weights (default: models/plate.pt).",
    )
    parser.add_argument(
        "--conf",
        type=float,
        default=0.4,
        help="Detection confidence threshold (default: 0.4).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    detector = PlateDetector(model_path=args.weights, confidence_threshold=args.conf)
    ocr = PlateOCR(gpu=False)
    summary = evaluate_dataset(
        images_dir=Path(args.images_dir),
        labels_csv=Path(args.labels),
        output_csv=Path(args.output),
        detector=detector,
        ocr=ocr,
    )
    print_summary(summary)


if __name__ == "__main__":
    main()
