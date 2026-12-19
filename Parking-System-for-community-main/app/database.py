"""Database configuration, SQLAlchemy session setup, and startup seeding."""

import os
from pathlib import Path
from typing import Generator

from dotenv import load_dotenv
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, declarative_base, sessionmaker

# Load optional .env file so DATABASE_URL can be configured without code changes.
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_SQLITE_URL = f"sqlite:///{(DATA_DIR / 'society_gate.db').as_posix()}"
DATABASE_URL = os.getenv("DATABASE_URL", DEFAULT_SQLITE_URL)

# SQLite needs check_same_thread=False for FastAPI multi-threaded request handling.
# Other databases like MySQL/PostgreSQL do not accept this argument.
connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True,
)

if DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _set_sqlite_wal_mode(dbapi_connection, _connection_record):
        """Enable SQLite WAL mode so the camera process and FastAPI server can access DB concurrently."""
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA busy_timeout=5000;")
        cursor.close()

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Base class inherited by all ORM table models in app/models.py.
Base = declarative_base()


def get_db() -> Generator[Session, None, None]:
    """Provide a SQLAlchemy session per request and close it afterward."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Create all database tables if they do not already exist and run safe column migrations."""
    # Import models here so SQLAlchemy registers every table on Base.metadata.
    from sqlalchemy import inspect, text
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)

    # Safe migration for existing SQLite/SQL databases created before vehicle_type was added.
    inspector = inspect(engine)
    if "vehicles" in inspector.get_table_names():
        existing_cols = {col["name"] for col in inspector.get_columns("vehicles")}
        if "vehicle_type" not in existing_cols:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "ALTER TABLE vehicles "
                        "ADD COLUMN vehicle_type VARCHAR(20) NOT NULL DEFAULT 'FOUR_WHEELER'"
                    )
                )


def seed_initial_data(db: Session) -> None:
    """Insert default admin user and 3 sample vehicles if the tables are empty."""
    from app.models import User, Vehicle
    from app.security import hash_password

    # 1. Seed default admin account (only if username 'admin' does not exist).
    existing_admin = db.query(User).filter(User.username == "admin").first()
    if existing_admin is None:
        admin_user = User(
            name="System Administrator",
            username="admin",
            password_hash=hash_password("admin123"),
            role="admin",
        )
        db.add(admin_user)

    # 2. Seed 3 sample Indian residential society vehicles if vehicles table is empty.
    if db.query(Vehicle).count() == 0:
        sample_vehicles = [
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
            Vehicle(
                reg_number="KA03MG4567",
                owner_name="Suresh Nair",
                contact="9900112233",
                flat_number="C-302",
            ),
        ]
        db.add_all(sample_vehicles)

    db.commit()
