"""Owner-managed CRUD for business staff availability and closures."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from uuid import UUID

from app.persistence.repositories import DuplicateEntityError

from app.persistence.models import BusinessHoliday, StaffTimeOff, StaffWeeklySchedule
from app.persistence.unit_of_work import UnitOfWork


class StaffAvailabilityAdminNotFound(Exception):
    """The business, staff member, or availability record is unavailable."""


class StaffAvailabilityAdminConflict(Exception):
    """The requested availability change conflicts with existing configuration."""


def _schedule_view(row: StaffWeeklySchedule) -> dict:
    return {
        "id": row.id,
        "weekday": row.weekday,
        "opens_at": row.opens_at,
        "closes_at": row.closes_at,
    }


def _time_off_view(row: StaffTimeOff) -> dict:
    starts_at = row.starts_at
    ends_at = row.ends_at
    if starts_at.tzinfo is None or starts_at.utcoffset() is None:
        starts_at = starts_at.replace(tzinfo=UTC)
    if ends_at.tzinfo is None or ends_at.utcoffset() is None:
        ends_at = ends_at.replace(tzinfo=UTC)
    return {
        "id": row.id,
        "staff_id": row.staff_id,
        "starts_at": starts_at.astimezone(UTC),
        "ends_at": ends_at.astimezone(UTC),
        "reason": row.reason,
        "active": row.active,
    }


def _holiday_view(row: BusinessHoliday) -> dict:
    return {
        "id": row.id,
        "holiday_date": row.holiday_date,
        "name": row.name,
        "active": row.active,
    }


class StaffAvailabilityAdminService:
    """Mutations run in one UoW and lock staff rows shared with booking."""

    def __init__(self, *, uow_factory: Callable[[], UnitOfWork]) -> None:
        self._uow_factory = uow_factory

    @staticmethod
    def _business(uow: UnitOfWork, *, tenant_id: str, business_id: str) -> None:
        if uow.businesses.get(tenant_id=tenant_id, business_id=business_id) is None:
            raise StaffAvailabilityAdminNotFound

    @staticmethod
    def _lock_all_staff(uow: UnitOfWork, *, tenant_id: str, business_id: str) -> None:
        uow.staff.lock_active_for_business(
            tenant_id=tenant_id, business_id=business_id,
        )

    def list_businesses(self, *, tenant_id: str) -> list[dict]:
        with self._uow_factory() as uow:
            rows = uow.businesses.list_for_tenant(tenant_id=tenant_id)
            return [
                {"id": row.id, "name": row.name, "timezone": row.timezone}
                for row in rows
            ]

    def list_staff_availability(self, *, tenant_id: str, business_id: str) -> list[dict]:
        with self._uow_factory() as uow:
            self._business(uow, tenant_id=tenant_id, business_id=business_id)
            staff = uow.staff.list_active(tenant_id=tenant_id, business_id=business_id)
            schedules = uow.staff_weekly_schedules.list_for_business(
                tenant_id=tenant_id, business_id=business_id,
            )
            by_staff: dict[UUID, list[dict]] = {}
            for row in schedules:
                by_staff.setdefault(row.staff_id, []).append(_schedule_view(row))
            return [{
                "staff_id": member.id,
                "display_name": member.display_name,
                "schedule_mode": member.schedule_mode,
                "weekly_schedule": sorted(
                    by_staff.get(member.id, []), key=lambda item: item["weekday"],
                ),
            } for member in staff]

    def update_staff_availability(
        self, *, tenant_id: str, business_id: str, staff_id: UUID,
        schedule_mode: str, weekly_schedule: list[dict], actor_id: UUID, actor_type: str = "workspace_user",
    ) -> dict:
        if schedule_mode not in {"inherit_business_hours", "custom"}:
            raise ValueError("Invalid staff schedule mode")
        weekdays = [int(item["weekday"]) for item in weekly_schedule]
        if len(weekdays) != len(set(weekdays)):
            raise ValueError("A staff schedule may contain only one window per weekday")
        for item in weekly_schedule:
            if item["opens_at"] == item["closes_at"]:
                raise ValueError("Opening and closing times must differ")

        with self._uow_factory() as uow:
            member = uow.staff.get_active_for_update(
                tenant_id=tenant_id, business_id=business_id, staff_id=staff_id,
            )
            if member is None:
                raise StaffAvailabilityAdminNotFound
            member.schedule_mode = schedule_mode
            existing = uow.staff_weekly_schedules.list_for_staff(
                tenant_id=tenant_id, business_id=business_id, staff_id=staff_id,
                include_inactive=True,
            )
            by_weekday = {row.weekday: row for row in existing}
            requested = {int(item["weekday"]): item for item in weekly_schedule}
            for weekday, row in by_weekday.items():
                item = requested.get(weekday)
                if item is None:
                    if row.active:
                        row.active = False
                        uow.staff_weekly_schedules.save(row)
                    continue
                row.opens_at = item["opens_at"]
                row.closes_at = item["closes_at"]
                row.active = True
                uow.staff_weekly_schedules.save(row)
            for weekday, item in requested.items():
                if weekday not in by_weekday:
                    uow.staff_weekly_schedules.add(StaffWeeklySchedule(
                        tenant_id=tenant_id, business_id=business_id, staff_id=staff_id,
                        weekday=weekday, opens_at=item["opens_at"],
                        closes_at=item["closes_at"], active=True,
                    ))
            uow.events.add(
                tenant_id=tenant_id, business_id=business_id, conversation_id=None,
                event_type="staff.availability.updated",
                payload={
                    "staff_id": str(staff_id), "actor_type": actor_type,
                    ("actor_workspace_user_id" if actor_type == "workspace_user" else "actor_api_key_id"): str(actor_id),
                    "schedule_mode": schedule_mode, "weekdays": sorted(requested),
                },
                source="workspace_admin",
            )
            active = [row for row in uow.staff_weekly_schedules.list_for_staff(
                tenant_id=tenant_id, business_id=business_id, staff_id=staff_id,
            ) if row.active]
            return {
                "staff_id": member.id,
                "display_name": member.display_name,
                "schedule_mode": member.schedule_mode,
                "weekly_schedule": sorted(
                    [_schedule_view(row) for row in active],
                    key=lambda item: item["weekday"],
                ),
            }

    def list_time_off(
        self, *, tenant_id: str, business_id: str, staff_id: UUID,
    ) -> list[dict]:
        with self._uow_factory() as uow:
            if uow.staff.get_active(
                tenant_id=tenant_id, business_id=business_id, staff_id=staff_id,
            ) is None:
                raise StaffAvailabilityAdminNotFound
            return [_time_off_view(row) for row in uow.staff_time_off.list_for_staff(
                tenant_id=tenant_id, business_id=business_id, staff_id=staff_id,
            )]

    def create_time_off(
        self, *, tenant_id: str, business_id: str, staff_id: UUID,
        starts_at: datetime, ends_at: datetime, reason: str | None, actor_id: UUID, actor_type: str = "workspace_user",
    ) -> dict:
        if (
            starts_at.tzinfo is None or starts_at.utcoffset() is None
            or ends_at.tzinfo is None or ends_at.utcoffset() is None
        ):
            raise ValueError("Time-off timestamps must include a timezone")
        start_utc, end_utc = starts_at.astimezone(UTC), ends_at.astimezone(UTC)
        if end_utc <= start_utc:
            raise ValueError("Time-off end must be after its start")
        with self._uow_factory() as uow:
            member = uow.staff.get_active_for_update(
                tenant_id=tenant_id, business_id=business_id, staff_id=staff_id,
            )
            if member is None:
                raise StaffAvailabilityAdminNotFound
            row = uow.staff_time_off.add(StaffTimeOff(
                tenant_id=tenant_id, business_id=business_id, staff_id=staff_id,
                starts_at=start_utc, ends_at=end_utc,
                reason=reason.strip() if reason and reason.strip() else None,
                active=True,
            ))
            uow.events.add(
                tenant_id=tenant_id, business_id=business_id, conversation_id=None,
                event_type="staff.time_off.created",
                payload={
                    "staff_id": str(staff_id), "time_off_id": str(row.id),
                    "actor_type": actor_type,
                    ("actor_workspace_user_id" if actor_type == "workspace_user" else "actor_api_key_id"): str(actor_id),
                    "starts_at": start_utc.isoformat(), "ends_at": end_utc.isoformat(),
                },
                source="workspace_admin",
            )
            return _time_off_view(row)

    def delete_time_off(
        self, *, tenant_id: str, business_id: str, staff_id: UUID,
        time_off_id: UUID, actor_id: UUID, actor_type: str = "workspace_user",
    ) -> None:
        with self._uow_factory() as uow:
            if uow.staff.get_active_for_update(
                tenant_id=tenant_id, business_id=business_id, staff_id=staff_id,
            ) is None:
                raise StaffAvailabilityAdminNotFound
            row = uow.staff_time_off.get_for_staff(
                tenant_id=tenant_id, business_id=business_id,
                staff_id=staff_id, time_off_id=time_off_id,
            )
            if row is None or not row.active:
                raise StaffAvailabilityAdminNotFound
            row.active = False
            uow.staff_time_off.save(row)
            uow.events.add(
                tenant_id=tenant_id, business_id=business_id, conversation_id=None,
                event_type="staff.time_off.cancelled",
                payload={
                    "staff_id": str(staff_id), "time_off_id": str(time_off_id),
                    "actor_type": actor_type,
                    ("actor_workspace_user_id" if actor_type == "workspace_user" else "actor_api_key_id"): str(actor_id),
                },
                source="workspace_admin",
            )

    def list_holidays(self, *, tenant_id: str, business_id: str) -> list[dict]:
        with self._uow_factory() as uow:
            self._business(uow, tenant_id=tenant_id, business_id=business_id)
            return [_holiday_view(row) for row in uow.business_holidays.list_for_business(
                tenant_id=tenant_id, business_id=business_id,
            )]

    def create_holiday(
        self, *, tenant_id: str, business_id: str,
        holiday_date: date, name: str, actor_id: UUID, actor_type: str = "workspace_user",
    ) -> dict:
        normalized_name = name.strip()
        if not normalized_name:
            raise ValueError("Holiday name is required")
        try:
            with self._uow_factory() as uow:
                self._business(uow, tenant_id=tenant_id, business_id=business_id)
                self._lock_all_staff(uow, tenant_id=tenant_id, business_id=business_id)
                row = uow.business_holidays.get_by_date(
                    tenant_id=tenant_id, business_id=business_id,
                    holiday_date=holiday_date,
                )
                if row is not None and row.active:
                    raise StaffAvailabilityAdminConflict("A holiday is already configured for this date")
                if row is None:
                    row = uow.business_holidays.add(BusinessHoliday(
                        tenant_id=tenant_id, business_id=business_id,
                        holiday_date=holiday_date, name=normalized_name, active=True,
                    ))
                else:
                    row.name = normalized_name
                    row.active = True
                    uow.business_holidays.save(row)
                uow.events.add(
                    tenant_id=tenant_id, business_id=business_id, conversation_id=None,
                    event_type="business.holiday.created",
                    payload={
                        "holiday_id": str(row.id), "holiday_date": holiday_date.isoformat(),
                        "actor_type": actor_type,
                    ("actor_workspace_user_id" if actor_type == "workspace_user" else "actor_api_key_id"): str(actor_id),
                    },
                    source="workspace_admin",
                )
                return _holiday_view(row)
        except DuplicateEntityError:
            raise StaffAvailabilityAdminConflict("A holiday is already configured for this date") from None

    def delete_holiday(
        self, *, tenant_id: str, business_id: str, holiday_id: UUID, actor_id: UUID, actor_type: str = "workspace_user",
    ) -> None:
        with self._uow_factory() as uow:
            self._business(uow, tenant_id=tenant_id, business_id=business_id)
            self._lock_all_staff(uow, tenant_id=tenant_id, business_id=business_id)
            row = uow.business_holidays.get_by_id(
                tenant_id=tenant_id, business_id=business_id, holiday_id=holiday_id,
            )
            if row is None or not row.active:
                raise StaffAvailabilityAdminNotFound
            row.active = False
            uow.business_holidays.save(row)
            uow.events.add(
                tenant_id=tenant_id, business_id=business_id, conversation_id=None,
                event_type="business.holiday.cancelled",
                payload={
                    "holiday_id": str(holiday_id),
                    "actor_type": actor_type,
                    ("actor_workspace_user_id" if actor_type == "workspace_user" else "actor_api_key_id"): str(actor_id),
                },
                source="workspace_admin",
            )


__all__ = [
    "StaffAvailabilityAdminConflict",
    "StaffAvailabilityAdminNotFound",
    "StaffAvailabilityAdminService",
]
