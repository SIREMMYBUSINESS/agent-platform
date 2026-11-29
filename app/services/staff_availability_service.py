"""Shared, timezone-aware filtering for business and staff availability."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Iterable
from zoneinfo import ZoneInfo

from app.services.routing_service import RoutingService


class StaffAvailabilityService:
    """Filter generated slots against business hours, staff schedules, holidays and leave.

    Weekly schedule times are local wall-clock values. Appointment timestamps and
    time-off intervals are absolute instants. Buffer minutes expand the occupied
    interval, matching the database overlap constraint introduced in migration 0037.
    """

    def __init__(self, routing: RoutingService | None = None) -> None:
        self._routing = routing or RoutingService()

    @staticmethod
    def _utc(value: datetime) -> datetime | None:
        if value.tzinfo is None or value.utcoffset() is None:
            # AppointmentSlot and StaffTimeOff timestamps are stored as UTC
            # instants. SQLite drops timezone metadata for DateTime(timezone=True),
            # while PostgreSQL returns aware values; normalize the SQLite form
            # to UTC rather than silently excluding every test/dev slot.
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @staticmethod
    def _resolve_local(value: datetime, zone: ZoneInfo, *, closing: bool) -> datetime | None:
        """Convert a wall time to UTC; reject nonexistent DST wall times.

        For an ambiguous fall-back wall time, opens use the first occurrence and
        closes use the second, so the whole repeated interval is represented.
        """
        naive = value.replace(tzinfo=None)
        fold = 1 if closing else 0
        aware = naive.replace(tzinfo=zone, fold=fold)
        utc_value = aware.astimezone(UTC)
        if utc_value.astimezone(zone).replace(tzinfo=None) != naive:
            return None
        return utc_value

    @classmethod
    def _inside_weekly_window(
        cls, start_utc: datetime, end_utc: datetime,
        rules: Iterable[object], zone: ZoneInfo,
    ) -> bool:
        active = [rule for rule in rules if getattr(rule, "active", True)]
        if not active:
            return False
        by_weekday = {int(rule.weekday): rule for rule in active}
        local_start = start_utc.astimezone(zone)
        local_end = end_utc.astimezone(zone)
        first_day = local_start.date() - timedelta(days=1)
        last_day = local_end.date()
        day = first_day
        while day <= last_day:
            rule = by_weekday.get(day.weekday())
            if rule is not None:
                opens = datetime.combine(day, rule.opens_at)
                close_day = day + timedelta(days=1) if rule.closes_at <= rule.opens_at else day
                closes = datetime.combine(close_day, rule.closes_at)
                opens_utc = cls._resolve_local(opens, zone, closing=False)
                closes_utc = cls._resolve_local(closes, zone, closing=True)
                if (
                    opens_utc is not None and closes_utc is not None
                    and opens_utc < closes_utc
                    and start_utc >= opens_utc and end_utc <= closes_utc
                ):
                    return True
            day += timedelta(days=1)
        return False

    @classmethod
    def _touches_holiday(
        cls, start_utc: datetime, end_utc: datetime,
        holidays: set[date], zone: ZoneInfo,
    ) -> bool:
        if not holidays:
            return False
        first = start_utc.astimezone(zone).date()
        # The occupied interval is half-open, so an end exactly at local midnight
        # does not consume the following date.
        last = (end_utc - timedelta(microseconds=1)).astimezone(zone).date()
        day = first
        while day <= last:
            if day in holidays:
                return True
            day += timedelta(days=1)
        return False

    def filter_slots(
        self,
        *,
        slots: Iterable[object],
        staff: Iterable[object],
        business: object,
        tenant: object,
        business_rules: Iterable[object],
        staff_schedules: Iterable[object] = (),
        staff_time_off: Iterable[object] = (),
        holidays: Iterable[object] = (),
        region_timezone: str | None = None,
    ) -> list[object]:
        zone = self._routing.resolve_business_timezone(
            business=business, tenant=tenant, region_timezone=region_timezone,
        )
        if zone is None:
            return []
        staff_by_id = {item.id: item for item in staff if getattr(item, "active", True)}
        schedules_by_staff: dict[object, list[object]] = {}
        for schedule in staff_schedules:
            if getattr(schedule, "active", True):
                schedules_by_staff.setdefault(schedule.staff_id, []).append(schedule)
        time_off_by_staff: dict[object, list[object]] = {}
        for item in staff_time_off:
            if getattr(item, "active", True):
                time_off_by_staff.setdefault(item.staff_id, []).append(item)
        holiday_dates = {
            item.holiday_date for item in holidays if getattr(item, "active", True)
        }
        result: list[object] = []
        for slot in slots:
            member = staff_by_id.get(slot.staff_id)
            if member is None:
                continue
            start = self._utc(slot.starts_at)
            end = self._utc(slot.ends_at)
            if start is None or end is None or end <= start:
                continue
            before = int(getattr(slot, "buffer_before_minutes", 0) or 0)
            after = int(getattr(slot, "buffer_after_minutes", 0) or 0)
            if before < 0 or after < 0:
                continue
            occupied_start = start - timedelta(minutes=before)
            occupied_end = end + timedelta(minutes=after)
            if self._touches_holiday(occupied_start, occupied_end, holiday_dates, zone):
                continue
            if not self._inside_weekly_window(
                occupied_start, occupied_end, business_rules, zone,
            ):
                continue

            mode = getattr(member, "schedule_mode", "inherit_business_hours")
            if mode == "custom":
                custom = schedules_by_staff.get(member.id, [])
                if not self._inside_weekly_window(occupied_start, occupied_end, custom, zone):
                    continue
            elif mode != "inherit_business_hours":
                continue

            leave_conflict = False
            for leave in time_off_by_staff.get(member.id, []):
                leave_start = self._utc(leave.starts_at)
                leave_end = self._utc(leave.ends_at)
                # Invalid/naive persisted intervals are treated as unavailable.
                if leave_start is None or leave_end is None or leave_end <= leave_start:
                    leave_conflict = True
                    break
                if occupied_start < leave_end and occupied_end > leave_start:
                    leave_conflict = True
                    break
            if not leave_conflict:
                result.append(slot)
        return result


__all__ = ["StaffAvailabilityService"]
