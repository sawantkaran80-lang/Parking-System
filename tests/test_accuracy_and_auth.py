"""Pytest tests for evaluation script, format cleaning, fuzzy matching, cooldown, and API auth."""

import csv
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from anpr.ocr import PlateOCR
from app.database import Base, get_db, seed_initial_data
from app.main import app
from app.models import User, Vehicle
from app.security import create_access_token, hash_password
from app.services import log_vehicle, verify_plate
from tests.evaluate import compute_char_accuracy, evaluate_dataset


# -------------------- Evaluation Script Tests --------------------
def test_evaluate_dataset_computes_metrics_and_saves_csv(tmp_path):
    """evaluate_dataset prints/returns detection rate, exact & char accuracy, and writes CSV."""
    images_dir = tmp_path / "imgs"
    images_dir.mkdir()
    for name in ("img1.jpg", "img2.jpg", "img3.jpg"):
        (images_dir / name).write_bytes(b"dummy")

    labels_csv = tmp_path / "labels.csv"
    labels_csv.write_text(
        "filename,true_plate\n"
        "img1.jpg,MH12AB1234\n"
        "img2.jpg,DL01CA9988\n"
        "img3.jpg,KA03MG4567\n"
        "missing.jpg,GJ01XX0001\n",
        encoding="utf-8",
    )
    output_csv = tmp_path / "out" / "results.csv"

    class _FakeDetector:
        def detect(self, frame):
            tag = int(frame[0, 0, 0])
            if tag == 3:  # img3 -> simulate missed detection
                return []
            return [{"bbox": (0, 0, 100, 40), "confidence": 0.9, "class_id": 0, "class_name": "plate"}]

        def crop_plate(self, frame, det, padding=10):
            return frame

    class _FakeOCR:
        def read_plate(self, crop):
            tag = int(crop[0, 0, 0])
            if tag == 1:
                return "MH12AB1234", 0.95, True   # exact match
            if tag == 2:
                return "DL01CA9980", 0.85, True   # 1-char error -> char acc = 0.9
            return "", 0.0, False

    def fake_loader(path):
        if path.name == "img1.jpg":
            return np.full((50, 120, 3), 1, dtype=np.uint8)
        if path.name == "img2.jpg":
            return np.full((50, 120, 3), 2, dtype=np.uint8)
        if path.name == "img3.jpg":
            return np.full((50, 120, 3), 3, dtype=np.uint8)
        return None

    summary = evaluate_dataset(
        images_dir=images_dir,
        labels_csv=labels_csv,
        output_csv=output_csv,
        detector=_FakeDetector(),
        ocr=_FakeOCR(),
        image_loader=fake_loader,
    )

    assert summary["total_images"] == 4
    assert summary["detected_count"] == 2
    assert summary["detection_rate_pct"] == 50.0
    assert summary["exact_matches"] == 1
    assert summary["exact_ocr_accuracy_pct"] == 25.0
    # char accuracies: 1.0 + 0.9 + 0.0 + 0.0 = 1.9 / 4 = 0.475 -> 47.5%
    assert summary["char_level_accuracy_pct"] == 47.5
    assert summary["avg_time_ms"] >= 0.0
    assert output_csv.is_file()

    with output_csv.open("r", encoding="utf-8") as f:
        saved_rows = list(csv.DictReader(f))
    assert len(saved_rows) == 4
    assert saved_rows[0]["exact_match"] == "True"
    assert saved_rows[1]["predicted_plate"] == "DL01CA9980"
    assert saved_rows[2]["status"] == "no_plate_detected"
    assert saved_rows[3]["status"] == "missing_or_unreadable_image"


def test_compute_char_accuracy():
    assert compute_char_accuracy("MH12AB1234", "MH12AB1234") == 1.0
    assert compute_char_accuracy("MH12AB1234", "MH12AB1230") == 0.9
    assert compute_char_accuracy("MH12AB1234", "") == 0.0


# -------------------- Format Cleaning Edge Cases --------------------
@pytest.mark.parametrize(
    "raw, expected_text, expected_valid",
    [
        (" \tmh\n 12 - ab / 1234 ", "MH12AB1234", True),
        ("01OISB851O", "OI01SB8510", True),  # 01->OI, OI->01, SB->SB, 851O->8510
        ("5K01A0001", "SK01A0001", True),    # 9-char plate with 5->S
        ("MH12AZ123", "MH12AZ123", False),   # only 3 trailing digits
    ],
)
def test_format_cleaning_edge_cases(raw, expected_text, expected_valid):
    clean, valid = PlateOCR.clean_plate_text(raw)
    assert clean == expected_text
    assert valid is expected_valid


# -------------------- Fuzzy Matching & Cooldown Edge Cases --------------------
@pytest.fixture()
def isolated_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = Session()
    db.add_all(
        [
            Vehicle(reg_number="MH12AB1234", owner_name="Owner A", contact="9000000001", flat_number="A-101"),
            Vehicle(reg_number="MH12AB1235", owner_name="Owner B", contact="9000000002", flat_number="A-102"),
        ]
    )
    db.commit()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def test_fuzzy_matching_prefers_exact_over_distance_one(isolated_db):
    """Exact match wins even when another registered vehicle has edit distance 1."""
    matched = verify_plate(isolated_db, "MH12AB1235")
    assert matched is not None
    assert matched.reg_number == "MH12AB1235"

    # Distance 2 from both -> None
    assert verify_plate(isolated_db, "MH12AB9999") is None


def test_cooldown_boundary_and_independent_plates(isolated_db):
    """Cooldown blocks at 44s, allows at 46s, and does not block a different plate."""
    v1 = verify_plate(isolated_db, "MH12AB1234")
    v2 = verify_plate(isolated_db, "MH12AB1235")

    log1 = log_vehicle(isolated_db, "MH12AB1234", v1, "ENTRY", confidence=0.9)
    assert log1 is not None

    # Different vehicle logs immediately without cooldown interference
    other_log = log_vehicle(isolated_db, "MH12AB1235", v2, "ENTRY", confidence=0.9)
    assert other_log is not None

    # 44s elapsed -> still blocked
    log1.timestamp = datetime.now(timezone.utc) - timedelta(seconds=44)
    isolated_db.commit()
    assert log_vehicle(isolated_db, "MH12AB1234", v1, "EXIT", confidence=0.9) is None

    # 46s elapsed -> allowed
    log1.timestamp = datetime.now(timezone.utc) - timedelta(seconds=46)
    isolated_db.commit()
    allowed = log_vehicle(isolated_db, "MH12AB1234", v1, "EXIT", confidence=0.9)
    assert allowed is not None
    assert allowed.type == "EXIT"


# -------------------- API Auth Edge Cases --------------------
def test_api_auth_expired_tampered_and_role_checks(tmp_path):
    """Expired/tampered tokens return 401; guard cannot access admin endpoints."""
    db_file = tmp_path / "auth_edge.db"
    engine = create_engine(f"sqlite:///{db_file.as_posix()}", connect_args={"check_same_thread": False})
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    seed_db = TestingSession()
    seed_initial_data(seed_db)
    seed_db.add(User(name="Guard", username="guard_edge", password_hash=hash_password("pass123"), role="guard"))
    seed_db.commit()
    seed_db.close()

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            # Expired JWT -> 401
            expired_token = create_access_token(
                {"sub": "admin", "role": "admin"},
                expires_delta=timedelta(minutes=-5),
            )
            assert client.get("/me", headers={"Authorization": f"Bearer {expired_token}"}).status_code == 401

            # Tampered JWT -> 401
            assert client.get("/me", headers={"Authorization": "Bearer invalid.jwt.token"}).status_code == 401

            # Guard login -> 200 on /logs, 403 on /vehicles CRUD
            login_resp = client.post("/login", json={"username": "guard_edge", "password": "pass123"})
            assert login_resp.status_code == 200
            guard_headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

            assert client.get("/logs", headers=guard_headers).status_code == 200
            assert client.get("/vehicles", headers=guard_headers).status_code == 403
            assert client.put(
                "/vehicles/1",
                json={"flat_number": "Z-999"},
                headers=guard_headers,
            ).status_code == 403
            assert client.delete("/vehicles/1", headers=guard_headers).status_code == 403
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
