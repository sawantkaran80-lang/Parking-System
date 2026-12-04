"""Unit tests for anpr.detector.PlateDetector (mocking Ultralytics YOLO)."""

import warnings
from types import SimpleNamespace

import numpy as np

from anpr.detector import PlateDetector


class _FakeTensor:
    """Minimal tensor-like wrapper supporting [0].tolist() and [0].item()."""

    def __init__(self, value):
        self._value = value

    def __getitem__(self, idx):
        return self

    def tolist(self):
        return list(self._value)

    def item(self):
        return self._value


class _FakeBox:
    def __init__(self, xyxy, conf, cls_id):
        self.xyxy = _FakeTensor(xyxy)
        self.conf = _FakeTensor(conf)
        self.cls = _FakeTensor(cls_id)


class _FakeYOLO:
    def __init__(self, boxes):
        self._boxes = boxes

    def predict(self, **kwargs):
        return [SimpleNamespace(boxes=self._boxes, names={0: "license_plate"})]


def test_fallback_warning_when_plate_weights_missing(monkeypatch, tmp_path):
    """If models/plate.pt does not exist, PlateDetector warns and loads yolov8n.pt."""
    loaded_paths = []

    def fake_load(weights_path):
        loaded_paths.append(weights_path)
        return _FakeYOLO([])

    monkeypatch.setattr(PlateDetector, "_load_yolo_model", staticmethod(fake_load))

    missing_weights = str(tmp_path / "missing_plate.pt")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        detector = PlateDetector(model_path=missing_weights)

    assert detector.using_fallback is True
    assert detector.active_model_path == "yolov8n.pt"
    assert loaded_paths == ["yolov8n.pt"]
    assert any("yolov8n.pt" in str(w.message) for w in caught)


def test_detect_returns_sorted_boxes_with_confidence(monkeypatch, tmp_path):
    """detect() formats boxes cleanly and sorts highest confidence first."""
    weights_file = tmp_path / "plate.pt"
    weights_file.write_bytes(b"fake-weights")

    fake_boxes = [
        _FakeBox([10.2, 20.4, 110.6, 70.1], 0.65, 0),
        _FakeBox([200.0, 150.0, 340.0, 210.0], 0.92, 0),
    ]
    monkeypatch.setattr(
        PlateDetector,
        "_load_yolo_model",
        staticmethod(lambda _: _FakeYOLO(fake_boxes)),
    )

    detector = PlateDetector(model_path=str(weights_file))
    assert detector.using_fallback is False

    frame = np.zeros((300, 400, 3), dtype=np.uint8)
    detections = detector.detect(frame)

    assert len(detections) == 2
    assert detections[0]["confidence"] == 0.92
    assert detections[0]["bbox"] == (200, 150, 340, 210)
    assert detections[0]["class_name"] == "license_plate"
    assert detections[1]["confidence"] == 0.65
    assert detections[1]["bbox"] == (10, 20, 111, 70)


def test_crop_plate_applies_padding_and_clamps_bounds():
    """crop_plate() adds padding and clamps safely inside frame boundaries."""
    frame = np.zeros((100, 200, 3), dtype=np.uint8)

    # Box near top-left edge: padding=10 clamps x1, y1 to 0
    crop = PlateDetector.crop_plate(frame, {"bbox": (5, 4, 50, 30)}, padding=10)
    assert crop is not None
    assert crop.shape == (40, 60, 3)  # y: 0..40 (40), x: 0..60 (60)

    # Tuple box near bottom-right edge: padding=15 clamps to 200x100
    crop_tuple = PlateDetector.crop_plate(frame, (170, 80, 195, 96), padding=15)
    assert crop_tuple is not None
    assert crop_tuple.shape == (35, 45, 3)  # y: 65..100 (35), x: 155..200 (45)
