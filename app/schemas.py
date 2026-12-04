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
class VehicleBase(BaseModel):
    reg_number: str = Field(..., min_length=4, max_length=20)
    owner_name: str = Field(..., min_length=1, max_length=100)
    contact: str = Field(..., min_length=5, max_length=20)
    flat_number: str = Field(..., min_length=1, max_length=20)


class VehicleCreate(VehicleBase):
    pass


class VehicleUpdate(BaseModel):
    reg_number: Optional[str] = Field(default=None, min_length=4, max_length=20)
    owner_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    contact: Optional[str] = Field(default=None, min_length=5, max_length=20)
    flat_number: Optional[str] = Field(default=None, min_length=1, max_length=20)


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
