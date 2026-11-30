"""Transport schemas for business staff availability administration."""

from datetime import date, datetime, time
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


ScheduleMode = Literal["inherit_business_hours", "custom"]



class StaffAvailabilityBusinessView(BaseModel):
    id: str
    name: str
    timezone: str


class StaffAvailabilityBusinessesResponse(BaseModel):
    items: list[StaffAvailabilityBusinessView]


class StaffWeeklyScheduleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weekday: int = Field(ge=0, le=6, description="Monday=0 through Sunday=6")
    opens_at: time
    closes_at: time


class StaffWeeklyScheduleView(BaseModel):
    id: UUID
    weekday: int
    opens_at: time
    closes_at: time


class StaffAvailabilityUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schedule_mode: ScheduleMode
    weekly_schedule: list[StaffWeeklyScheduleInput] = Field(default_factory=list)


class StaffAvailabilityView(BaseModel):
    staff_id: UUID
    display_name: str
    schedule_mode: ScheduleMode
    weekly_schedule: list[StaffWeeklyScheduleView]


class StaffAvailabilityListResponse(BaseModel):
    items: list[StaffAvailabilityView]


class StaffTimeOffCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    starts_at: datetime
    ends_at: datetime
    reason: str | None = Field(default=None, max_length=500)


class StaffTimeOffView(BaseModel):
    id: UUID
    staff_id: UUID
    starts_at: datetime
    ends_at: datetime
    reason: str | None
    active: bool


class StaffTimeOffListResponse(BaseModel):
    items: list[StaffTimeOffView]


class BusinessHolidayCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    holiday_date: date
    name: str = Field(min_length=1, max_length=160)


class BusinessHolidayView(BaseModel):
    id: UUID
    holiday_date: date
    name: str
    active: bool


class BusinessHolidayListResponse(BaseModel):
    items: list[BusinessHolidayView]
