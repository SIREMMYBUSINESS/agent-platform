from __future__ import annotations

from datetime import UTC, date, datetime, time
from types import SimpleNamespace
from uuid import UUID

from app.persistence.models import (
    BusinessHoliday, Business, Contact, Staff, StaffTimeOff, StaffWeeklySchedule, Tenant,
)
from app.services.routing_service import RoutingService
from app.services.staff_availability_service import StaffAvailabilityService


def _staff(mode: str = "inherit_business_hours"):
    return SimpleNamespace(id=UUID(int=11), active=True, schedule_mode=mode)


def _slot(start: datetime, end: datetime, *, before: int = 0, after: int = 0):
    return SimpleNamespace(
        id=UUID(int=21), staff_id=UUID(int=11), starts_at=start, ends_at=end,
        buffer_before_minutes=before, buffer_after_minutes=after,
    )


def _business(timezone_name: str = "America/New_York"):
    return SimpleNamespace(timezone=timezone_name)


def _tenant(timezone_name: str = "UTC"):
    return SimpleNamespace(default_timezone=timezone_name)


def _monday_hours(opens=time(9), closes=time(17)):
    return [SimpleNamespace(
        weekday=0, opens_at=opens, closes_at=closes, active=True,
    )]


def test_legacy_staff_inherits_business_hours_without_custom_schedule():
    slot = _slot(datetime(2026, 11, 30, 15, tzinfo=UTC),
                 datetime(2026, 11, 30, 16, tzinfo=UTC))
    result = StaffAvailabilityService().filter_slots(
        slots=[slot], staff=[_staff()], business=_business(), tenant=_tenant(),
        business_rules=_monday_hours(),
    )
    assert result == [slot]


def test_custom_staff_schedule_restricts_business_hours():
    slot = _slot(datetime(2026, 11, 30, 15, tzinfo=UTC),
                 datetime(2026, 11, 30, 16, tzinfo=UTC))
    custom = [SimpleNamespace(
        staff_id=UUID(int=11), weekday=0, opens_at=time(11), closes_at=time(15),
        active=True,
    )]
    result = StaffAvailabilityService().filter_slots(
        slots=[slot], staff=[_staff("custom")], business=_business(), tenant=_tenant(),
        business_rules=_monday_hours(), staff_schedules=custom,
    )
    assert result == []


def test_custom_staff_without_schedule_is_unavailable():
    slot = _slot(datetime(2026, 11, 30, 15, tzinfo=UTC),
                 datetime(2026, 11, 30, 16, tzinfo=UTC))
    result = StaffAvailabilityService().filter_slots(
        slots=[slot], staff=[_staff("custom")], business=_business(), tenant=_tenant(),
        business_rules=_monday_hours(),
    )
    assert result == []


def test_slot_buffer_is_compared_with_staff_time_off():
    slot = _slot(datetime(2026, 11, 30, 15, tzinfo=UTC),
                 datetime(2026, 11, 30, 16, tzinfo=UTC), before=30)
    leave = [SimpleNamespace(
        staff_id=UUID(int=11),
        starts_at=datetime(2026, 11, 30, 14, 45, tzinfo=UTC),
        ends_at=datetime(2026, 11, 30, 14, 55, tzinfo=UTC),
        active=True,
    )]
    result = StaffAvailabilityService().filter_slots(
        slots=[slot], staff=[_staff()], business=_business(), tenant=_tenant(),
        business_rules=_monday_hours(), staff_time_off=leave,
    )
    assert result == []


def test_business_holiday_blocks_staff_slot_even_when_weekly_hours_are_open():
    slot = _slot(datetime(2026, 11, 30, 15, tzinfo=UTC),
                 datetime(2026, 11, 30, 16, tzinfo=UTC))
    holidays = [SimpleNamespace(
        holiday_date=date(2026, 11, 30), active=True,
    )]
    result = StaffAvailabilityService().filter_slots(
        slots=[slot], staff=[_staff()], business=_business(), tenant=_tenant(),
        business_rules=_monday_hours(), holidays=holidays,
    )
    assert result == []


def test_missing_business_hours_fail_closed():
    slot = _slot(datetime(2026, 11, 30, 15, tzinfo=UTC),
                 datetime(2026, 11, 30, 16, tzinfo=UTC))
    result = StaffAvailabilityService().filter_slots(
        slots=[slot], staff=[_staff()], business=_business(), tenant=_tenant(),
        business_rules=[],
    )
    assert result == []


def test_nonexistent_dst_wall_time_fails_closed():
    slot = _slot(datetime(2026, 3, 8, 7, 30, tzinfo=UTC),
                 datetime(2026, 3, 8, 8, 0, tzinfo=UTC))
    sunday = [SimpleNamespace(
        weekday=6, opens_at=time(2, 30), closes_at=time(4), active=True,
    )]
    result = StaffAvailabilityService().filter_slots(
        slots=[slot], staff=[_staff()], business=_business(), tenant=_tenant(),
        business_rules=sunday,
    )
    assert result == []


def test_overnight_business_window_covers_following_morning():
    slot = _slot(datetime(2026, 12, 1, 2, tzinfo=UTC),
                 datetime(2026, 12, 1, 3, tzinfo=UTC))
    monday_night = [SimpleNamespace(
        weekday=0, opens_at=time(22), closes_at=time(6), active=True,
    )]
    result = StaffAvailabilityService().filter_slots(
        slots=[slot], staff=[_staff()], business=_business("UTC"), tenant=_tenant(),
        business_rules=monday_night,
    )
    assert result == [slot]


def test_routing_service_marks_holiday_closed_for_voice_and_sms():
    business = _business("America/New_York")
    tenant = _tenant()
    contact = SimpleNamespace(timezone=None)
    rules = _monday_hours()
    holiday = SimpleNamespace(holiday_date=date(2026, 11, 30), active=True)
    decision = RoutingService().evaluate(
        business=business, contact=contact, tenant=tenant, rules=rules,
        now=datetime(2026, 11, 30, 15, tzinfo=UTC), holidays=[holiday],
    )
    assert decision.safely_configured is True
    assert decision.is_open is False


def test_timezone_resolution_falls_back_to_region_then_tenant():
    routing = RoutingService()
    business = SimpleNamespace(timezone="not/a-zone")
    tenant = _tenant("Europe/London")
    assert routing.resolve_business_timezone(
        business=business, tenant=tenant, region_timezone="America/New_York",
    ).key == "America/New_York"
    assert routing.resolve_business_timezone(
        business=business, tenant=tenant,
    ).key == "Europe/London"
    assert routing.resolve_business_timezone(
        business=business, tenant=_tenant("not/a-zone"),
    ) is None
