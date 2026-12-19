"""Pydantic schemas for request validation and API responses."""

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


# -------------------- Auth & User Schemas --------------------
class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=50)
    password: str = Field(..., min_length=1, max_length=100)


class UserBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    username: str = Field(..., min_length=2, max_length=50)
    role: Literal["admin", "guard"] = "guard"


class UserCreate(UserBase):
    password: str = Field(..., min_length=4, max_length=100)


class UserResponse(UserBase):
    id: int

    model_config = ConfigDict(from_attributes=True)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


# -------------------- Vehicle Schemas --------------------
VehicleType = Literal["TWO_WHEELER", "FOUR_WHEELER"]


class VehicleBase(BaseModel):
    reg_number: str = Field(..., min_length=4, max_length=20)
    owner_name: str = Field(..., min_length=1, max_length=100)
    contact: str = Field(..., min_length=5, max_length=20)
    flat_number: str = Field(..., min_length=1, max_length=20)
    vehicle_type: VehicleType = "FOUR_WHEELER"


class VehicleCreate(VehicleBase):
    pass


class VehicleUpdate(BaseModel):
    reg_number: Optional[str] = Field(default=None, min_length=4, max_length=20)
    owner_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    contact: Optional[str] = Field(default=None, min_length=5, max_length=20)
    flat_number: Optional[str] = Field(default=None, min_length=1, max_length=20)
    vehicle_type: Optional[VehicleType] = None


class VehicleResponse(VehicleBase):
    id: int

    model_config = ConfigDict(from_attributes=True)


# -------------------- Vehicle Log Schemas --------------------
class VehicleLogBase(BaseModel):
    detected_number: str = Field(..., min_length=1, max_length=20)
    type: Literal["ENTRY", "EXIT"]
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class VehicleLogCreate(VehicleLogBase):
    vehicle_id: Optional[int] = None


class VehicleLogResponse(VehicleLogBase):
    id: int
    vehicle_id: Optional[int] = None
    timestamp: datetime
    owner_name: Optional[str] = None
    flat_number: Optional[str] = None
    is_registered: bool = False

    model_config = ConfigDict(from_attributes=True)


class PaginatedLogsResponse(BaseModel):
    items: List[VehicleLogResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


# -------------------- Alert Schemas --------------------
class AlertBase(BaseModel):
    log_id: int
    alert_type: str = Field(default="UNREGISTERED", max_length=50)
    status: Literal["OPEN", "REVIEWED", "RESOLVED"] = "OPEN"


class AlertCreate(AlertBase):
    pass


class AlertUpdate(BaseModel):
    status: Literal["OPEN", "REVIEWED", "RESOLVED"] = "REVIEWED"


class AlertResponse(AlertBase):
    id: int
    alert_time: datetime
    detected_number: Optional[str] = None
    movement_type: Optional[str] = None
    confidence: Optional[float] = None

    model_config = ConfigDict(from_attributes=True)


class PaginatedAlertsResponse(BaseModel):
    items: List[AlertResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


# -------------------- Stats Schema --------------------
class StatsResponse(BaseModel):
    date: str
    today_entries: int
    today_exits: int
    unregistered_count: int
    open_alerts: int
    total_vehicles: int


# -------------------- Quick Plate Lookup Schema --------------------
class VehicleLookupResponse(BaseModel):
    queried_number: str
    registered: bool
    match_type: Literal["exact", "fuzzy", "none"] = "none"
    vehicle: Optional[VehicleResponse] = None
    recent_logs: List[VehicleLogResponse] = Field(default_factory=list)


# -------------------- Parking Map Schemas --------------------
ParkingSlotStatus = Literal["AVAILABLE", "OCCUPIED"]


class ParkingSlotLayoutItem(BaseModel):
    label: str = Field(..., min_length=1, max_length=20)
    row: int = Field(..., ge=0, lt=30)
    col: int = Field(..., ge=0, lt=30)
    slot_type: VehicleType = "FOUR_WHEELER"
    is_active: bool = True


class ParkingLayoutResponse(BaseModel):
    id: int
    grid_rows: int
    grid_cols: int
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ParkingLayoutUpdateRequest(BaseModel):
    grid_rows: int = Field(..., ge=1, le=30, description="Number of grid rows (1 to 30).")
    grid_cols: int = Field(..., ge=1, le=30, description="Number of grid columns (1 to 30).")
    slots: List[ParkingSlotLayoutItem] = Field(default_factory=list)
    confirm_remove_occupied: bool = Field(
        default=False,
        description="Set true to confirm removal of occupied slots outside the resized grid or disabled.",
    )


class ParkingSlotOccupant(BaseModel):
    log_id: int
    plate_number: str
    owner_name: Optional[str] = None
    flat_number: Optional[str] = None
    vehicle_type: Optional[str] = None
    entry_time: datetime
    duration_minutes: int
    is_registered: bool = False


class ParkingSlotResponse(BaseModel):
    id: int
    label: str
    row: int
    col: int
    slot_type: VehicleType
    status: ParkingSlotStatus
    current_log_id: Optional[int] = None
    is_active: bool
    occupant: Optional[ParkingSlotOccupant] = None

    model_config = ConfigDict(from_attributes=True)


class ParkingSlotPatchRequest(BaseModel):
    action: Literal["ASSIGN", "FREE"]
    plate_number: Optional[str] = Field(default=None, max_length=20)
    slot_type: Optional[VehicleType] = None


class ParkingTypeSummary(BaseModel):
    total: int
    available: int
    occupied: int


class ParkingSummaryResponse(BaseModel):
    grid_rows: int
    grid_cols: int
    two_wheeler: ParkingTypeSummary
    four_wheeler: ParkingTypeSummary
    total_active: int
    total_available: int
    total_occupied: int
