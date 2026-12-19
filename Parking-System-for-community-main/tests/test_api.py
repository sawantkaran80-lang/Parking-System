"""Integration tests for FastAPI backend API routers, JWT auth, RBAC, and CORS."""

from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from anpr.pipeline import ANPRPipeline, get_pipeline
from app.database import Base, get_db, seed_initial_data
from app.main import app
from app.models import User, VehicleLog
from app.routers import detect as detect_router
from app.security import hash_password


class _MockDetector:
    def detect(self, frame):
        return [{"bbox": (10, 10, 120, 50), "confidence": 0.94, "class_id": 0, "class_name": "plate"}]

    def crop_plate(self, frame, box, padding=10):
        return frame


class _MockOCR:
    def __init__(self, plate_text="MH12AB1234", conf=0.91, valid=True):
        self.plate_text = plate_text
        self.conf = conf
        self.valid = valid

    def read_plate(self, crop):
        return self.plate_text, self.conf, self.valid


@pytest.fixture()
def api_client(tmp_path, monkeypatch):
    """Provide a TestClient backed by an isolated temporary SQLite database and captures dir."""
    import anpr.pipeline as pipeline_mod

    captures_dir = tmp_path / "captures"
    fake_img = captures_dir / "last_plate.jpg"
    fake_meta = captures_dir / "last_plate.json"
    monkeypatch.setattr(pipeline_mod, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(pipeline_mod, "LAST_PLATE_IMAGE_PATH", fake_img)
    monkeypatch.setattr(pipeline_mod, "LAST_PLATE_META_PATH", fake_meta)
    monkeypatch.setattr(detect_router, "LAST_PLATE_IMAGE_PATH", fake_img)
    monkeypatch.setattr(detect_router, "LAST_PLATE_META_PATH", fake_meta)

    db_file = tmp_path / "test_api.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    # Seed admin + 3 vehicles + 1 security guard account
    seed_db = TestingSession()
    seed_initial_data(seed_db)
    guard_user = User(
        name="Gate Guard",
        username="guard1",
        password_hash=hash_password("guard123"),
        role="guard",
    )
    seed_db.add(guard_user)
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


def _login(client: TestClient, username: str, password: str) -> dict:
    resp = client.post("/login", json={"username": username, "password": password})
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_login_and_rbac(api_client):
    """Verify JWT login, invalid login rejection, and admin vs guard permissions."""
    client, _ = api_client

    # Invalid password -> 401
    bad = client.post("/login", json={"username": "admin", "password": "wrong"})
    assert bad.status_code == 401

    # Unauthenticated request -> 401
    assert client.get("/vehicles").status_code == 401
    assert client.get("/logs").status_code == 401

    # Guard login succeeds and can view logs/alerts/stats, but NOT /vehicles
    guard_headers = _login(client, "guard1", "guard123")
    me_guard = client.get("/me", headers=guard_headers)
    assert me_guard.status_code == 200
    assert me_guard.json()["role"] == "guard"

    assert client.get("/vehicles", headers=guard_headers).status_code == 403
    assert client.post(
        "/vehicles",
        json={"reg_number": "MH01AA1111", "owner_name": "Test", "contact": "9999999999", "flat_number": "D-1"},
        headers=guard_headers,
    ).status_code == 403
    assert client.get("/logs", headers=guard_headers).status_code == 200
    assert client.get("/alerts", headers=guard_headers).status_code == 200
    assert client.get("/stats", headers=guard_headers).status_code == 200


def test_vehicles_crud_admin_only(api_client):
    """Admin can list, create, update, and delete registered vehicles."""
    client, _ = api_client
    admin_headers = _login(client, "admin", "admin123")

    # List seeded vehicles
    list_resp = client.get("/vehicles", headers=admin_headers)
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 3

    # Create new vehicle (normalizes spaces/case)
    create_resp = client.post(
        "/vehicles",
        json={
            "reg_number": "gj 05 ab 7777",
            "owner_name": "Amit Patel",
            "contact": "9898989898",
            "flat_number": "D-402",
        },
        headers=admin_headers,
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    assert created["reg_number"] == "GJ05AB7777"
    vehicle_id = created["id"]

    # Duplicate plate returns 409 Conflict
    dup_resp = client.post(
        "/vehicles",
        json={
            "reg_number": "GJ05AB7777",
            "owner_name": "Dup",
            "contact": "9898989898",
            "flat_number": "D-403",
        },
        headers=admin_headers,
    )
    assert dup_resp.status_code == 409

    # Update vehicle
    upd_resp = client.put(
        f"/vehicles/{vehicle_id}",
        json={"flat_number": "D-405"},
        headers=admin_headers,
    )
    assert upd_resp.status_code == 200
    assert upd_resp.json()["flat_number"] == "D-405"

    # Search filter
    search_resp = client.get("/vehicles?search=GJ05", headers=admin_headers)
    assert len(search_resp.json()) == 1

    # Delete vehicle
    del_resp = client.delete(f"/vehicles/{vehicle_id}", headers=admin_headers)
    assert del_resp.status_code == 204
    assert client.get(f"/vehicles/{vehicle_id}", headers=admin_headers).status_code == 404


def test_detect_logs_alerts_and_stats_flow(api_client, monkeypatch):
    """Test POST /detect -> GET /logs filters/pagination -> GET/PATCH /alerts -> GET /stats."""
    client, TestingSession = api_client
    guard_headers = _login(client, "guard1", "guard123")

    # Mock image decode so test does not require opencv-python installed
    monkeypatch.setattr(
        detect_router,
        "decode_image_bytes",
        lambda raw: np.zeros((100, 300, 3), dtype=np.uint8),
    )

    # 1. Detect registered vehicle MH12AB1234
    reg_pipeline = ANPRPipeline(detector=_MockDetector(), ocr=_MockOCR("MH12AB1234", 0.91, True))
    app.dependency_overrides[get_pipeline] = lambda: reg_pipeline

    resp1 = client.post(
        "/detect?gate_type=ENTRY",
        files={"file": ("car.jpg", b"fake-jpeg-bytes", "image/jpeg")},
        headers=guard_headers,
    )
    assert resp1.status_code == 200
    data1 = resp1.json()
    assert data1["detected"] is True
    assert data1["registered"] is True
    assert data1["plate_number"] == "MH12AB1234"
    assert data1["log"]["type"] == "ENTRY"
    assert data1["alert_created"] is False

    # 2. Detect unregistered vehicle UP16ZZ9999 -> creates log + UNREGISTERED alert
    unreg_pipeline = ANPRPipeline(detector=_MockDetector(), ocr=_MockOCR("UP16ZZ9999", 0.85, True))
    app.dependency_overrides[get_pipeline] = lambda: unreg_pipeline

    resp2 = client.post(
        "/detect?gate_type=ENTRY",
        files={"file": ("guest.jpg", b"fake-jpeg-bytes", "image/jpeg")},
        headers=guard_headers,
    )
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data2["detected"] is True
    assert data2["registered"] is False
    assert data2["alert_created"] is True

    # 3. Backdate an older EXIT log to test date range + pagination + type filters
    db = TestingSession()
    yesterday_log = VehicleLog(
        vehicle_id=None,
        detected_number="RJ14AB0001",
        timestamp=datetime.now(timezone.utc) - timedelta(days=2),
        type="EXIT",
        confidence=0.80,
    )
    db.add(yesterday_log)
    db.commit()
    db.close()

    today_str = datetime.now(timezone.utc).date().isoformat()
    logs_today = client.get(f"/logs?start_date={today_str}&end_date={today_str}", headers=guard_headers)
    assert logs_today.status_code == 200
    assert logs_today.json()["total"] == 2

    logs_number = client.get("/logs?number=MH12", headers=guard_headers)
    assert logs_number.json()["total"] == 1
    assert logs_number.json()["items"][0]["owner_name"] == "Rajesh Sharma"

    logs_exit = client.get("/logs?type=EXIT", headers=guard_headers)
    assert logs_exit.json()["total"] == 1
    assert logs_exit.json()["items"][0]["detected_number"] == "RJ14AB0001"

    logs_page = client.get("/logs?page=1&page_size=2", headers=guard_headers)
    assert len(logs_page.json()["items"]) == 2
    assert logs_page.json()["total"] == 3
    assert logs_page.json()["total_pages"] == 2

    # 4. Alerts: list OPEN alerts and PATCH /{id} to mark REVIEWED
    alerts_resp = client.get("/alerts?status=OPEN", headers=guard_headers)
    assert alerts_resp.status_code == 200
    assert alerts_resp.json()["total"] == 1
    alert_id = alerts_resp.json()["items"][0]["id"]

    patch_resp = client.patch(f"/alerts/{alert_id}", headers=guard_headers)
    assert patch_resp.status_code == 200
    assert patch_resp.json()["status"] == "REVIEWED"

    # 5. Stats: today's entries=2, exits=0, unregistered=1, open_alerts=0
    stats_resp = client.get("/stats", headers=guard_headers)
    assert stats_resp.status_code == 200
    stats = stats_resp.json()
    assert stats["today_entries"] == 2
    assert stats["today_exits"] == 0
    assert stats["unregistered_count"] == 1
    assert stats["open_alerts"] == 0
    assert stats["total_vehicles"] == 3


def test_cors_headers_enabled(api_client):
    """Verify CORS middleware responds with Access-Control-Allow-Origin."""
    client, _ = api_client
    resp = client.get("/health", headers={"Origin": "http://localhost:3000"})
    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "*"


def test_dashboard_assets_and_last_plate_endpoints(api_client):
    """Verify dashboard HTML/CSS/JS load cleanly and /last-plate endpoints work."""
    client, _ = api_client
    guard_headers = _login(client, "guard1", "guard123")

    # Dashboard HTML + static assets
    assert client.get("/").status_code == 200
    assert client.get("/static/style.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200

    # Before any image exists
    empty_meta = client.get("/last-plate", headers=guard_headers)
    assert empty_meta.status_code == 200
    assert empty_meta.json()["available"] is False
    assert client.get("/last-plate-image").status_code == 404

    # When a plate image is saved
    detect_router.LAST_PLATE_IMAGE_PATH.parent.mkdir(parents=True, exist_ok=True)
    detect_router.LAST_PLATE_IMAGE_PATH.write_bytes(b"\xff\xd8\xff\xe0fake-jpg")
    detect_router.LAST_PLATE_META_PATH.write_text(
        '{"plate_number":"MH12AB1234","confidence":0.94,"registered":true}',
        encoding="utf-8",
    )

    meta_resp = client.get("/last-plate", headers=guard_headers)
    assert meta_resp.status_code == 200
    assert meta_resp.json()["available"] is True
    assert meta_resp.json()["plate_number"] == "MH12AB1234"

    img_resp = client.get("/last-plate-image")
    assert img_resp.status_code == 200
    assert img_resp.headers["cache-control"] == "no-store"


def test_manage_users_admin_only(api_client):
    """Verify admin-only user listing, creation, duplicate rejection, and self-delete guard."""
    client, _ = api_client
    admin_headers = _login(client, "admin", "admin123")
    guard_headers = _login(client, "guard1", "guard123")

    # Guard cannot access /users
    assert client.get("/users", headers=guard_headers).status_code == 403

    # Admin lists seeded admin + guard1
    users_resp = client.get("/users", headers=admin_headers)
    assert users_resp.status_code == 200
    users = users_resp.json()
    assert len(users) == 2

    # Admin creates a new guard account
    create_resp = client.post(
        "/users",
        json={"name": "Night Guard", "username": "guard2", "password": "secret", "role": "guard"},
        headers=admin_headers,
    )
    assert create_resp.status_code == 201
    new_user = create_resp.json()
    assert new_user["username"] == "guard2"
    assert new_user["role"] == "guard"

    # Duplicate username rejected
    dup_resp = client.post(
        "/users",
        json={"name": "Dup", "username": "guard2", "password": "secret", "role": "guard"},
        headers=admin_headers,
    )
    assert dup_resp.status_code == 409

    # New guard can log in
    assert _login(client, "guard2", "secret")["Authorization"].startswith("Bearer ")

    # Admin cannot delete own account
    admin_id = next(u["id"] for u in users if u["username"] == "admin")
    assert client.delete(f"/users/{admin_id}", headers=admin_headers).status_code == 400

    # Admin deletes guard2
    assert client.delete(f"/users/{new_user['id']}", headers=admin_headers).status_code == 204


def test_quick_vehicle_check_and_csv_exports(api_client):
    """Verify quick plate lookup and downloadable CSV reports for logs and alerts."""
    client, TestingSession = api_client
    guard_headers = _login(client, "guard1", "guard123")

    # Seed one registered and one unregistered log via pipeline override
    def make_reg_pipeline():
        return ANPRPipeline(detector=_MockDetector(), ocr=_MockOCR("MH12AB1234", 0.95, True))

    def make_unreg_pipeline():
        return ANPRPipeline(detector=_MockDetector(), ocr=_MockOCR("MH14XY9999", 0.88, True))

    app.dependency_overrides[get_pipeline] = make_reg_pipeline
    fake_img = np.zeros((20, 40, 3), dtype=np.uint8)
    import cv2

    ok, buf = cv2.imencode(".jpg", fake_img)
    assert ok
    assert (
        client.post("/detect", files={"file": ("a.jpg", buf.tobytes(), "image/jpeg")}, headers=guard_headers).status_code
        == 200
    )

    app.dependency_overrides[get_pipeline] = make_unreg_pipeline
    assert (
        client.post("/detect", files={"file": ("b.jpg", buf.tobytes(), "image/jpeg")}, headers=guard_headers).status_code
        == 200
    )

    # Quick lookup: exact match
    exact = client.get("/vehicles/check?number=mh 12 ab 1234", headers=guard_headers)
    assert exact.status_code == 200
    assert exact.json()["registered"] is True
    assert exact.json()["match_type"] == "exact"
    assert exact.json()["vehicle"]["owner_name"] == "Rajesh Sharma"
    assert len(exact.json()["recent_logs"]) == 1

    # Quick lookup: fuzzy match (1 char difference)
    fuzzy = client.get("/vehicles/check?number=MH12AB1235", headers=guard_headers)
    assert fuzzy.status_code == 200
    assert fuzzy.json()["registered"] is True
    assert fuzzy.json()["match_type"] == "fuzzy"

    # Quick lookup: unregistered
    unreg = client.get("/vehicles/check?number=MH14XY9999", headers=guard_headers)
    assert unreg.status_code == 200
    assert unreg.json()["registered"] is False
    assert unreg.json()["match_type"] == "none"

    # CSV export: logs
    logs_csv = client.get("/logs/export", headers=guard_headers)
    assert logs_csv.status_code == 200
    assert "text/csv" in logs_csv.headers["content-type"]
    assert "MH12AB1234" in logs_csv.text
    assert "MH14XY9999" in logs_csv.text

    # CSV export: alerts
    alerts_csv = client.get("/alerts/export?status=OPEN", headers=guard_headers)
    assert alerts_csv.status_code == 200
    assert "text/csv" in alerts_csv.headers["content-type"]
    assert "MH14XY9999" in alerts_csv.text
    assert "MH12AB1234" not in alerts_csv.text


def test_demo_simulator_and_analytics(api_client):
    """Verify simulated scans, demo seeding, plate image capture, and analytics endpoint."""
    client, _ = api_client
    guard_headers = _login(client, "guard1", "guard123")

    # Simulate registered entry
    reg_sim = client.post(
        "/demo/simulate",
        json={"plate_number": "MH12AB1234", "gate_type": "ENTRY", "confidence": 0.96},
        headers=guard_headers,
    )
    assert reg_sim.status_code == 200
    assert reg_sim.json()["registered"] is True
    assert reg_sim.json()["alert_created"] is False

    # Simulate unregistered alert
    unreg_sim = client.post(
        "/demo/simulate",
        json={"plate_number": "MH14XY9999", "gate_type": "ENTRY", "confidence": 0.89},
        headers=guard_headers,
    )
    assert unreg_sim.status_code == 200
    assert unreg_sim.json()["registered"] is False
    assert unreg_sim.json()["alert_created"] is True

    # Seed sample day activity
    seed_resp = client.post("/demo/seed", headers=guard_headers)
    assert seed_resp.status_code == 200
    assert seed_resp.json()["created_logs"] >= 5
    assert seed_resp.json()["created_alerts"] >= 1

    # Verify analytics endpoint
    analytics_resp = client.get("/analytics", headers=guard_headers)
    assert analytics_resp.status_code == 200
    data = analytics_resp.json()
    assert len(data["hourly"]) == 8
    assert data["total_logs"] >= 7
    assert data["registered_total"] >= 1
    assert data["unregistered_total"] >= 1
    assert 0.0 < data["avg_confidence"] <= 1.0
