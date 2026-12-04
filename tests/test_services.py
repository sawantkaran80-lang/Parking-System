"""Unit tests for app.services (plate verification, logging, cooldown, and alerts)."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Alert, Vehicle, VehicleLog
from app.services import determine_movement_type, log_vehicle, verify_plate


@pytest.fixture()
def db_session():
    """Provide a clean in-memory SQLite session seeded with sample vehicles."""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = TestingSession()

    db.add_all(
        [
            Vehicle(
                reg_number="MH12AB1234",
                owner_name="Rajesh Sharma",
                contact="9876543210",
                flat_number="A-101",
            ),
            Vehicle(
                reg_number="DL01CA9988",
                owner_name="Priya Verma",
                contact="9811223344",
                flat_number="B-204",
            ),
        ]
    )
    db.commit()

    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def test_verify_plate_exact_and_fuzzy_match(db_session):
    """verify_plate finds exact match first, then Levenshtein distance <= 1."""
    # Exact match (normalized spacing/case)
    exact = verify_plate(db_session, "mh 12 ab 1234")
    assert exact is not None
    assert exact.reg_number == "MH12AB1234"

    # Fuzzy match: 1 substitution (distance = 1)
    fuzzy_sub = verify_plate(db_session, "MH12AB1239")
    assert fuzzy_sub is not None
    assert fuzzy_sub.reg_number == "MH12AB1234"

    # Fuzzy match: 1 deletion (distance = 1)
    fuzzy_del = verify_plate(db_session, "DL01CA998")
    assert fuzzy_del is not None
    assert fuzzy_del.reg_number == "DL01CA9988"

    # Fuzzy match: 1 insertion (distance = 1)
    fuzzy_ins = verify_plate(db_session, "DL01CA99881")
    assert fuzzy_ins is not None
    assert fuzzy_ins.reg_number == "DL01CA9988"

    # Distance >= 2 should NOT match
    unmatched = verify_plate(db_session, "MH12XY1234")
    assert unmatched is None


def test_log_vehicle_registered_vs_unregistered_creates_alert(db_session):
    """Registered vehicle logs without alert; unregistered vehicle creates UNREGISTERED alert."""
    vehicle = verify_plate(db_session, "MH12AB1234")
    reg_log = log_vehicle(db_session, "MH12AB1234", vehicle, "ENTRY", confidence=0.93)

    assert reg_log is not None
    assert reg_log.vehicle_id == vehicle.id
    assert reg_log.type == "ENTRY"
    assert reg_log.confidence == 0.93
    assert db_session.query(Alert).count() == 0

    # Unregistered vehicle -> vehicle=None -> creates Alert(alert_type='UNREGISTERED')
    unreg_log = log_vehicle(db_session, "GJ01ZZ0007", None, "ENTRY", confidence=0.81)
    assert unreg_log is not None
    assert unreg_log.vehicle_id is None
    assert unreg_log.detected_number == "GJ01ZZ0007"

    alerts = db_session.query(Alert).all()
    assert len(alerts) == 1
    assert alerts[0].log_id == unreg_log.id
    assert alerts[0].alert_type == "UNREGISTERED"
    assert alerts[0].status == "OPEN"


def test_log_vehicle_45_second_cooldown(db_session):
    """Same plate logged within 45 seconds is ignored; allowed once cooldown expires."""
    vehicle = verify_plate(db_session, "DL01CA9988")

    first_log = log_vehicle(db_session, "DL01CA9988", vehicle, "ENTRY", confidence=0.90)
    assert first_log is not None

    # Immediate repeat detection -> ignored by 45s cooldown
    ignored_log = log_vehicle(db_session, "DL01CA9988", vehicle, "EXIT", confidence=0.91)
    assert ignored_log is None
    assert db_session.query(VehicleLog).count() == 1

    # Simulate 46 seconds passing since first_log
    first_log.timestamp = datetime.now(timezone.utc) - timedelta(seconds=46)
    db_session.commit()

    second_log = log_vehicle(db_session, "DL01CA9988", vehicle, "EXIT", confidence=0.92)
    assert second_log is not None
    assert second_log.type == "EXIT"
    assert db_session.query(VehicleLog).count() == 2


def test_entry_exit_configured_mode_and_auto_toggle(db_session):
    """Configured mode overrides toggle; None/'AUTO' toggles based on last log."""
    vehicle = verify_plate(db_session, "MH12AB1234")

    # No prior log -> auto defaults to ENTRY
    assert determine_movement_type(db_session, "MH12AB1234", vehicle=vehicle, camera_mode=None) == "ENTRY"

    # Configured camera mode takes priority
    assert determine_movement_type(db_session, "MH12AB1234", vehicle=vehicle, camera_mode="EXIT") == "EXIT"

    # Log first movement in AUTO mode -> ENTRY
    log1 = log_vehicle(db_session, "MH12AB1234", vehicle, movement_type="AUTO", confidence=0.88)
    assert log1 is not None
    assert log1.type == "ENTRY"

    # Expire cooldown, then log with movement_type=None -> toggles to EXIT
    log1.timestamp = datetime.now(timezone.utc) - timedelta(seconds=50)
    db_session.commit()

    log2 = log_vehicle(db_session, "MH12AB1234", vehicle, movement_type=None, confidence=0.89)
    assert log2 is not None
    assert log2.type == "EXIT"

    # Expire cooldown again -> toggles back to ENTRY
    log2.timestamp = datetime.now(timezone.utc) - timedelta(seconds=50)
    db_session.commit()

    log3 = log_vehicle(db_session, "MH12AB1234", vehicle, movement_type=None, confidence=0.95)
    assert log3 is not None
    assert log3.type == "ENTRY"
