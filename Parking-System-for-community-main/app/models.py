"""SQLAlchemy ORM models for the Society Gate ANPR system."""

from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import relationship

from app.database import Base


def utc_now() -> datetime:
    """Return current UTC timestamp (naive-free helper for default columns)."""
    return datetime.now(timezone.utc)


class User(Base):
    """System user account (Admin or Security Guard)."""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    username = Column(String(50), unique=True, index=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(20), nullable=False, default="guard")  # "admin" or "guard"


class Vehicle(Base):
    """Registered society resident vehicle."""

    __tablename__ = "vehicles"

    id = Column(Integer, primary_key=True, index=True)
    reg_number = Column(String(20), unique=True, index=True, nullable=False)
    owner_name = Column(String(100), nullable=False)
    contact = Column(String(20), nullable=False)
    flat_number = Column(String(20), nullable=False)
    # Vehicle category used for parking slot matching: "TWO_WHEELER" or "FOUR_WHEELER".
    vehicle_type = Column(String(20), nullable=False, default="FOUR_WHEELER", server_default="FOUR_WHEELER")

    # One vehicle can have many entry/exit logs.
    logs = relationship("VehicleLog", back_populates="vehicle")


class VehicleLog(Base):
    """Gate entry/exit record created after plate detection and OCR."""

    __tablename__ = "vehicle_logs"

    id = Column(Integer, primary_key=True, index=True)
    # Nullable because unregistered vehicles do not exist in the vehicles table.
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"), nullable=True, index=True)
    detected_number = Column(String(20), index=True, nullable=False)
    timestamp = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    type = Column(String(10), nullable=False)  # "ENTRY" or "EXIT"
    confidence = Column(Float, nullable=False, default=0.0)

    vehicle = relationship("Vehicle", back_populates="logs")
    alerts = relationship("Alert", back_populates="log", cascade="all, delete-orphan")


class Alert(Base):
    """Security alert generated for unregistered or flagged vehicle detections."""

    __tablename__ = "alerts"

    id = Column(Integer, primary_key=True, index=True)
    log_id = Column(Integer, ForeignKey("vehicle_logs.id"), nullable=False, index=True)
    alert_type = Column(String(50), nullable=False, default="UNREGISTERED_VEHICLE")
    alert_time = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    status = Column(String(20), nullable=False, default="OPEN")  # "OPEN" or "RESOLVED"

    log = relationship("VehicleLog", back_populates="alerts")


class ParkingLayout(Base):
    """Single-row configuration storing the grid dimensions of the society parking map."""

    __tablename__ = "parking_layouts"

    id = Column(Integer, primary_key=True, index=True)
    grid_rows = Column(Integer, nullable=False, default=4)
    grid_cols = Column(Integer, nullable=False, default=8)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class ParkingSlot(Base):
    """Represents one parking cell on the grid (two-wheeler or four-wheeler slot)."""

    __tablename__ = "parking_slots"
    __table_args__ = (
        UniqueConstraint("row", "col", name="uq_parking_slot_row_col"),
    )

    id = Column(Integer, primary_key=True, index=True)
    label = Column(String(20), nullable=False, index=True)  # e.g. "A1", "B3"
    row = Column(Integer, nullable=False)
    col = Column(Integer, nullable=False)
    slot_type = Column(String(20), nullable=False, default="FOUR_WHEELER")  # "TWO_WHEELER" | "FOUR_WHEELER"
    status = Column(String(20), nullable=False, default="AVAILABLE")  # "AVAILABLE" | "OCCUPIED"
    current_log_id = Column(Integer, ForeignKey("vehicle_logs.id", ondelete="SET NULL"), nullable=True, index=True)
    is_active = Column(Boolean, nullable=False, default=True)

    current_log = relationship("VehicleLog", foreign_keys=[current_log_id])
