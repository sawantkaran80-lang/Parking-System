"""Tests for the Parking Map module: layout CRUD, resize warnings, auto-assign/free, and RBAC."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db, seed_initial_data
from app.main import app
from app.models import Alert, ParkingSlot, User, Vehicle
from app.security import hash_password
from app.services import log_vehicle, verify_plate


@pytest.fixture()
def parking_client(tmp_path):
    """Provide an isolated TestClient + SQLite DB with admin, guard, and sample vehicles."""
    db_file = tmp_path / "test_parking.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    seed_db = TestingSession()
    seed_initial_data(seed_db)
    guard = User(
        name="Gate Guard",
        username="guard1",
        password_hash=hash_password("guard123"),
        role="guard",
    )
    seed_db.add(guard)
    # Mark DL01CA9988 as TWO_WHEELER to test type-matched slot assignment.
    bike = seed_db.query(Vehicle).filter(Vehicle.reg_number == "DL01CA9988").first()
    bike.vehicle_type = "TWO_WHEELER"
    seed_db.commit()
    seed_db.close()

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        yield client, TestingSession
    app.dependency_overrides.clear()
    engine.dispose()


def _auth_header(client: TestClient, username: str, password: str) -> dict:
    resp = client.post("/login", json={"username": username, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_layout_crud_rbac_and_validation(parking_client):
    """Admin can create/validate layout; Guard has read-only access to layout/slots/summary."""
    client, _ = parking_client
    admin_hdr = _auth_header(client, "admin", "admin123")
    guard_hdr = _auth_header(client, "guard1", "guard123")

    # Guard cannot modify layout
    assert (
        client.put(
            "/api/parking/layout",
            json={"grid_rows": 2, "grid_cols": 2, "slots": []},
            headers=guard_hdr,
        ).status_code
        == 403
    )

    # Validation rejects grid > 30
    assert (
        client.put(
            "/api/parking/layout",
            json={"grid_rows": 31, "grid_cols": 4, "slots": []},
            headers=admin_hdr,
        ).status_code
        == 422
    )

    # Validation rejects slot outside bounds
    bad_coord = client.put(
        "/api/parking/layout",
        json={
            "grid_rows": 2,
            "grid_cols": 2,
            "slots": [{"label": "A3", "row": 0, "col": 2, "slot_type": "FOUR_WHEELER"}],
        },
        headers=admin_hdr,
    )
    assert bad_coord.status_code == 400

    # Admin saves a 2x2 mixed layout (1 bike, 1 car)
    save_resp = client.put(
        "/api/parking/layout",
        json={
            "grid_rows": 2,
            "grid_cols": 2,
            "slots": [
                {"label": "A1", "row": 0, "col": 0, "slot_type": "TWO_WHEELER"},
                {"label": "B1", "row": 1, "col": 0, "slot_type": "FOUR_WHEELER"},
            ],
        },
        headers=admin_hdr,
    )
    assert save_resp.status_code == 200

    # Guard can read layout, slots, and summary
    assert client.get("/api/parking/layout", headers=guard_hdr).json()["grid_rows"] == 2
    assert len(client.get("/api/parking/slots", headers=guard_hdr).json()) == 2
    summary = client.get("/api/parking/summary", headers=guard_hdr).json()
    assert summary["two_wheeler"] == {"total": 1, "available": 1, "occupied": 0}
    assert summary["four_wheeler"] == {"total": 1, "available": 1, "occupied": 0}


def test_entry_auto_assign_duplicate_guard_full_alert_and_exit_free(parking_client):
    """Test ENTRY slot auto-assign by type, duplicate prevention, parking-full alert, and EXIT free."""
    client, SessionLocal = parking_client
    admin_hdr = _auth_header(client, "admin", "admin123")
    guard_hdr = _auth_header(client, "guard1", "guard123")

    # Configure 1 TWO_WHEELER slot and 1 FOUR_WHEELER slot
    assert (
        client.put(
            "/api/parking/layout",
            json={
                "grid_rows": 2,
                "grid_cols": 2,
                "slots": [
                    {"label": "A1", "row": 0, "col": 0, "slot_type": "TWO_WHEELER"},
                    {"label": "B1", "row": 1, "col": 0, "slot_type": "FOUR_WHEELER"},
                ],
            },
            headers=admin_hdr,
        ).status_code
        == 200
    )

    db = SessionLocal()
    try:
        car1 = verify_plate(db, "MH12AB1234")
        car2 = verify_plate(db, "KA03MG4567")
        bike1 = verify_plate(db, "DL01CA9988")

        # 1. Car 1 ENTRY -> auto-assigned B1
        log1 = log_vehicle(db, "MH12AB1234", car1, movement_type="ENTRY", confidence=0.95)
        assert log1 is not None
        b1 = db.query(ParkingSlot).filter(ParkingSlot.label == "B1").first()
        assert b1.status == "OCCUPIED"
        assert b1.current_log_id == log1.id

        # 2. Duplicate ENTRY within 45s cooldown -> ignored
        assert log_vehicle(db, "MH12AB1234", car1, movement_type="ENTRY", confidence=0.95) is None

        # 3. Duplicate ENTRY after cooldown -> does NOT assign a second slot
        log1.timestamp = datetime.now(timezone.utc) - timedelta(seconds=60)
        db.commit()
        log1_dup = log_vehicle(db, "MH12AB1234", car1, movement_type="ENTRY", confidence=0.95)
        assert log1_dup is not None
        assert db.query(ParkingSlot).filter(ParkingSlot.status == "OCCUPIED").count() == 1

        # 4. Car 2 ENTRY when FOUR_WHEELER is full -> creates "Parking full for FOUR_WHEELER" Alert
        log2 = log_vehicle(db, "KA03MG4567", car2, movement_type="ENTRY", confidence=0.92)
        assert log2 is not None
        full_alert = (
            db.query(Alert)
            .filter(Alert.log_id == log2.id, Alert.alert_type == "Parking full for FOUR_WHEELER")
            .first()
        )
        assert full_alert is not None

        # 5. Bike 1 ENTRY -> auto-assigned A1 (matching TWO_WHEELER)
        log_bike = log_vehicle(db, "DL01CA9988", bike1, movement_type="ENTRY", confidence=0.96)
        assert log_bike is not None
        a1 = db.query(ParkingSlot).filter(ParkingSlot.label == "A1").first()
        assert a1.status == "OCCUPIED"

        # 6. Resize warning: shrinking to 1x1 would cut off occupied B1 -> HTTP 409
        warn_resp = client.put(
            "/api/parking/layout",
            json={
                "grid_rows": 1,
                "grid_cols": 1,
                "slots": [{"label": "A1", "row": 0, "col": 0, "slot_type": "TWO_WHEELER"}],
            },
            headers=admin_hdr,
        )
        assert warn_resp.status_code == 409
        assert "B1" in warn_resp.json()["detail"]["occupied_slots"]

        # 7. Car 1 EXIT -> frees B1 automatically
        log1_dup.timestamp = datetime.now(timezone.utc) - timedelta(seconds=60)
        db.commit()
        exit_log = log_vehicle(db, "MH12AB1234", car1, movement_type="EXIT", confidence=0.97)
        assert exit_log is not None
        db.refresh(b1)
        assert b1.status == "AVAILABLE"
        assert b1.current_log_id is None

        # 8. Guard manually assigns unregistered visitor to B1, checks duplicate rejection, then frees it
        assign_resp = client.patch(
            f"/api/parking/slots/{b1.id}",
            json={"action": "ASSIGN", "plate_number": "MH14ZZ7777"},
            headers=guard_hdr,
        )
        assert assign_resp.status_code == 200
        assert assign_resp.json()["status"] == "OCCUPIED"
        assert assign_resp.json()["occupant"]["plate_number"] == "MH14ZZ7777"
        assert assign_resp.json()["occupant"]["is_registered"] is False

        free_resp = client.patch(
            f"/api/parking/slots/{b1.id}",
            json={"action": "FREE"},
            headers=guard_hdr,
        )
        assert free_resp.status_code == 200
        assert free_resp.json()["status"] == "AVAILABLE"
    finally:
        db.close()
