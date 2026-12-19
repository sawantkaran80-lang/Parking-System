"""Unit tests for anpr.pipeline (majority voting, every-3rd-frame loop, CLI)."""

import sys
from types import SimpleNamespace

import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import anpr.pipeline as pipeline_mod
from anpr.pipeline import ANPRPipeline, PlateVoteBuffer, _parse_cli_args, run_camera
from app.database import Base, seed_initial_data
from app.models import VehicleLog


def test_plate_vote_buffer_majority_voting():
    """PlateVoteBuffer requires 3 matching reads in a 5-read window before confirming."""
    voter = PlateVoteBuffer(window_size=5, min_votes=3)

    assert voter.add("MH12AB1234", 0.90) is None
    assert voter.add("MH12A81234", 0.70) is None  # noisy OCR glitch
    assert voter.add("MH12AB1234", 0.92) is None  # 2 votes so far
    assert voter.add("NH12AB1234", 0.65) is None  # noisy OCR glitch

    confirmed = voter.add("MH12AB1234", 0.94)     # 3rd vote in last 5 -> confirmed!
    assert confirmed is not None
    plate, avg_conf = confirmed
    assert plate == "MH12AB1234"
    assert avg_conf == pytest.approx(0.92, abs=1e-4)

    voter.clear()
    assert voter.add("MH12AB1234", 0.90) is None


def test_run_camera_every_third_frame_majority_vote_and_logs(tmp_path, monkeypatch):
    """run_camera processes every 3rd frame, confirms via majority vote, saves crop, and logs."""
    # Isolated SQLite DB for this test
    db_file = tmp_path / "cam_test.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    seed_db = TestingSession()
    seed_initial_data(seed_db)
    seed_db.close()

    # Fake OpenCV module with 9 frames
    released = {"done": False}
    dummy_frame = np.zeros((120, 320, 3), dtype=np.uint8)

    class _FakeCap:
        def __init__(self, source):
            self.calls = 0

        def isOpened(self):
            return True

        def read(self):
            if self.calls >= 9:
                return False, None
            self.calls += 1
            return True, dummy_frame

        def release(self):
            released["done"] = True

    fake_cv2 = SimpleNamespace(
        VideoCapture=_FakeCap,
        FONT_HERSHEY_SIMPLEX=0,
        LINE_AA=16,
        imwrite=lambda path, img: True,
        rectangle=lambda *a, **kw: None,
        putText=lambda *a, **kw: None,
        imshow=lambda *a, **kw: None,
        waitKey=lambda *a, **kw: 0,
        destroyAllWindows=lambda: None,
    )
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)

    # Point captures dir to tmp_path
    monkeypatch.setattr(pipeline_mod, "CAPTURES_DIR", tmp_path / "captures")
    monkeypatch.setattr(pipeline_mod, "LAST_PLATE_IMAGE_PATH", tmp_path / "captures" / "last_plate.jpg")
    monkeypatch.setattr(pipeline_mod, "LAST_PLATE_META_PATH", tmp_path / "captures" / "last_plate.json")

    detect_calls = {"count": 0}

    class _FakeDetector:
        def detect(self, frame):
            detect_calls["count"] += 1
            return [{"bbox": (10, 10, 110, 50), "confidence": 0.90, "class_id": 0, "class_name": "plate"}]

        def crop_plate(self, frame, box, padding=10):
            return frame[10:50, 10:110]

    class _FakeOCR:
        def read_plate(self, crop):
            return "MH12AB1234", 0.91, True

    fake_pipeline = ANPRPipeline(detector=_FakeDetector(), ocr=_FakeOCR())

    run_camera(
        source="0",
        mode="entry",
        show_preview=False,
        max_frames=9,
        pipeline=fake_pipeline,
        db_session_factory=TestingSession,
    )

    # Frames 0, 3, 6 -> 3 detector runs out of 9 frames
    assert detect_calls["count"] == 3
    assert released["done"] is True

    # Majority vote (3 reads) confirmed on frame 6 and logged ENTRY to DB
    verify_db = TestingSession()
    logs = verify_db.query(VehicleLog).all()
    verify_db.close()
    engine.dispose()

    assert len(logs) == 1
    assert logs[0].detected_number == "MH12AB1234"
    assert logs[0].type == "ENTRY"
    assert logs[0].vehicle_id is not None


def test_pipeline_cli_arguments(monkeypatch):
    """CLI accepts --source 0 --mode entry cleanly."""
    monkeypatch.setattr(sys, "argv", ["anpr.pipeline", "--source", "0", "--mode", "entry"])
    args = _parse_cli_args()
    assert args.source == "0"
    assert args.mode == "entry"
