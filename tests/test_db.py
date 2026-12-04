"""Tests for database table creation, startup seeding, and basic endpoints."""

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

import app.database as db_mod
import app.main as main_mod
from app.database import Base, seed_initial_data
from app.main import app
from app.models import Alert, User, Vehicle, VehicleLog
from app.security import verify_password


def test_app_startup_creates_tables_and_seeds_data(tmp_path, monkeypatch):
    """Startup should create all 4 tables and seed 1 admin + 3 sample vehicles."""
    test_db_file = tmp_path / "startup_test.db"
    test_engine = create_engine(
        f"sqlite:///{test_db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    monkeypatch.setattr(db_mod, "engine", test_engine)
    monkeypatch.setattr(db_mod, "SessionLocal", TestingSession)
    monkeypatch.setattr(main_mod, "SessionLocal", TestingSession)

    try:
        with TestClient(app) as client:
            health_resp = client.get("/health")
            assert health_resp.status_code == 200
            assert health_resp.json() == {"status": "ok"}

            home_resp = client.get("/")
            assert home_resp.status_code == 200
            assert "Society Gate ANPR Dashboard" in home_resp.text

        inspector = inspect(test_engine)
        table_names = set(inspector.get_table_names())
        assert {"users", "vehicles", "vehicle_logs", "alerts"}.issubset(table_names)

        db = TestingSession()
        try:
            admin = db.query(User).filter(User.username == "admin").first()
            assert admin is not None
            assert admin.role == "admin"
            assert admin.password_hash != "admin123"
            assert verify_password("admin123", admin.password_hash) is True

            vehicles = db.query(Vehicle).all()
            assert len(vehicles) == 3
            reg_numbers = {v.reg_number for v in vehicles}
            assert {"MH12AB1234", "DL01CA9988", "KA03MG4567"} == reg_numbers

            seed_initial_data(db)
            assert db.query(Vehicle).count() == 3
        finally:
            db.close()
    finally:
        test_engine.dispose()


def test_unregistered_log_and_alert_relationship():
    """VehicleLog supports nullable vehicle_id and links cleanly to Alert."""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    db = TestingSession()
    try:
        log = VehicleLog(
            vehicle_id=None,
            detected_number="GJ01XX0001",
            type="ENTRY",
            confidence=0.91,
        )
        db.add(log)
        db.commit()
        db.refresh(log)

        alert = Alert(
            log_id=log.id,
            alert_type="UNREGISTERED_VEHICLE",
            status="OPEN",
        )
        db.add(alert)
        db.commit()
        db.refresh(alert)

        assert alert.log.id == log.id
        assert log.vehicle is None
    finally:
        db.close()
        engine.dispose()
