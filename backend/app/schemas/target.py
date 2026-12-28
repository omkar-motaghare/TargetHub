from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.target_capability import (
    TargetCapabilityCreate,
    TargetCapabilityPublicResponse,
    TargetCapabilityResponse,
)

TargetStatus = Literal["available", "maintenance", "retired"]


class TargetBase(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = None
    vendor: str | None = Field(default=None, max_length=100)
    board_model: str | None = Field(default=None, max_length=100)
    serial_number: str | None = Field(default=None, max_length=100)
    lab_name: str | None = Field(default=None, max_length=100)
    location: str | None = Field(default=None, max_length=100)
    status: TargetStatus = "available"
    status_reason: str | None = Field(default=None, max_length=500)
    enabled: bool = True


class Availability(BaseModel):
    state: str
    reason: str | None = None
    reserved_by: str | None = None
    reserved_until: datetime | None = None
    next_reservation_at: datetime | None = None
    next_reserved_by: str | None = None


class TargetCreate(TargetBase):
    capabilities: list[TargetCapabilityCreate] = Field(default_factory=list)


class TargetUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None
    vendor: str | None = Field(default=None, max_length=100)
    board_model: str | None = Field(default=None, max_length=100)
    serial_number: str | None = Field(default=None, max_length=100)
    lab_name: str | None = Field(default=None, max_length=100)
    location: str | None = Field(default=None, max_length=100)
    status: TargetStatus | None = None
    status_reason: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None


class TargetResponse(TargetBase):
    id: str
    capabilities: list[TargetCapabilityResponse] = Field(default_factory=list)
    teams: list[str] = Field(default_factory=list, description="Teams this board is restricted to (empty: open to all)")
    availability: Availability | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TargetPublicResponse(TargetBase):
    id: str
    capabilities: list[TargetCapabilityPublicResponse] = Field(default_factory=list)
    teams: list[str] = Field(default_factory=list, description="Teams this board is restricted to (empty: open to all)")
    availability: Availability | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
