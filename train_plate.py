"""
Fine-tune YOLOv8n on a YOLO-format license plate dataset (CPU friendly).

How to get the dataset (Roboflow or Kaggle):
1. Roboflow Universe:
   - Search for "Indian License Plate" or "License Plate Recognition".
   - Click Download -> Format: "YOLOv8" -> Download ZIP.
   - Extract into: data/dataset/ (so data/dataset/data.yaml exists).
2. Kaggle:
   - Download a YOLO-format Indian number plate dataset (must contain train/, valid/, data.yaml).
   - Extract into: data/dataset/ and check that paths inside data.yaml point to train/images and valid/images.

Run training:
    python train_plate.py --data data/dataset/data.yaml --epochs 50
"""

import argparse
import shutil
from pathlib import Path

from ultralytics import YOLO


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fine-tune YOLOv8n for license plate detection.")
    parser.add_argument(
        "--data",
        default="data/dataset/data.yaml",
        help="Path to YOLO dataset config file (default: data/dataset/data.yaml).",
    )
    parser.add_argument(
        "--base-model",
        default="yolov8n.pt",
        help="Pretrained base YOLOv8 weights to fine-tune (default: yolov8n.pt).",
    )
    parser.add_argument(
        "--epochs",
        type=int,
        default=50,
        help="Number of training epochs (default: 50).",
    )
    parser.add_argument(
        "--imgsz",
        type=int,
        default=640,
        help="Input image size; lower to 416 for faster CPU training (default: 640).",
    )
    parser.add_argument(
        "--batch",
        type=int,
        default=8,
        help="Batch size; keep small (4-8) for laptop CPUs (default: 8).",
    )
    parser.add_argument(
        "--device",
        default="cpu",
        help="Training device: 'cpu' or GPU index like '0' (default: cpu).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=2,
        help="DataLoader worker threads (default: 2, safe on Windows laptops).",
    )
    parser.add_argument(
        "--output",
        default="models/plate.pt",
        help="Where to copy the best trained weights (default: models/plate.pt).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    data_yaml = Path(args.data)

    if not data_yaml.is_file():
        print(f"ERROR: Dataset file not found at '{data_yaml}'.")
        print("Download a YOLOv8-format license plate dataset from Roboflow or Kaggle,")
        print("extract it into 'data/dataset/', and ensure 'data/dataset/data.yaml' exists.")
        raise SystemExit(1)

    print(f"Starting CPU-friendly YOLOv8n fine-tuning for {args.epochs} epochs...")
    model = YOLO(args.base_model)

    results = model.train(
        data=str(data_yaml),
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=args.device,
        workers=args.workers,
        project="runs/detect",
        name="plate_detector",
        exist_ok=True,
        patience=15,  # Early stop if validation metric stops improving
        cache=False,  # Avoid high RAM usage on normal laptops
    )

    # Locate best.pt produced by Ultralytics and copy it to models/plate.pt
    save_dir = Path(getattr(results, "save_dir", "runs/detect/plate_detector"))
    best_weights = save_dir / "weights" / "best.pt"
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if best_weights.is_file():
        shutil.copy2(best_weights, output_path)
        print(f"Training complete! Best weights copied to: {output_path}")
    else:
        print(f"Training finished, but '{best_weights}' was not found. Check '{save_dir}'.")


if __name__ == "__main__":
    main()
