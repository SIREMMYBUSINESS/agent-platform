import { useEffect, useState, type FormEvent } from "react";
import { Form, Link, redirect, useRevalidator } from "react-router";
import type { Route } from "./+types/availability";
import { readSessionCredential } from "../.server/session";

const API_BASE = (import.meta.env.VITE_PLATFORM_API_URL || "").replace(/\/$/, "");
const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"] as const;

type Business = { id: string; name: string; timezone: string };
type WeeklyWindow = { id: string; weekday: number; opens_at: string; closes_at: string };
type StaffMember = {
  staff_id: string;
  display_name: string;
  schedule_mode: "inherit_business_hours" | "custom";
  weekly_schedule: WeeklyWindow[];
};
type TimeOff = {
  id: string;
  staff_id: string;
  starts_at: string;
  ends_at: string;
  reason: string | null;
  active: boolean;
};
type Holiday = { id: string; holiday_date: string; name: string; active: boolean };
type DayEditor = { enabled: boolean; opensAt: string; closesAt: string };
type Tab = "schedule" | "time-off" | "holidays";
type BusinessList = { items: Business[] };
type StaffList = { items: StaffMember[] };
type TimeOffList = { items: TimeOff[] };
type HolidayList = { items: Holiday[] };

class AvailabilityApiError extends Error {
  constructor(readonly status: number, message: string) { super(message); }
}

function safeApiMessage(error: unknown) {
  if (error instanceof AvailabilityApiError) {
    if (error.status === 401) return "Your workspace session expired. Sign in again.";
    if (error.status === 403) return "Staff availability is restricted to verified workspace owners and admins. Sign in with your work email rather than an API key.";
    if (error.status === 404) return "The selected business, staff member, or availability record is no longer available.";
    if (error.status === 409) return error.message || "This availability record conflicts with an existing entry.";
    if (error.status === 422) return error.message || "Check the submitted dates and times.";
    return error.message || "The staff availability service returned HTTP " + error.status + ".";
  }
  return "The staff availability service could not be reached. Check API availability and retry.";
}

async function fetchPlatform<T>(path: string, credential: string): Promise<T> {
  if (!API_BASE) throw new Error("The platform API is not configured.");
  const response = await fetch(API_BASE + path, {
    headers: { Authorization: "Bearer " + credential, Accept: "application/json" },
    redirect: "follow",
  });
  if (response.url && new URL(response.url).origin !== new URL(API_BASE).origin) {
    throw new Error("The staging API redirected to an unexpected host.");
  }
  const payload = await response.json().catch(() => ({})) as { detail?: unknown };
  if (!response.ok) {
    throw new AvailabilityApiError(
      response.status,
      typeof payload.detail === "string" ? payload.detail : "Request failed (" + response.status + ").",
    );
  }
  return payload as T;
}

export function meta() {
  return [
    { title: "Staff availability | Agent Platform Workspace" },
    { name: "description", content: "Manage staff schedules, time off, and business holidays." },
    { name: "robots", content: "noindex, nofollow" },
  ];
}
export function headers() { return { "Cache-Control": "private, no-store, max-age=0" }; }

export async function loader({ request, context }: Route.LoaderArgs) {
  const secret = context.cloudflare.env.SESSION_ENCRYPTION_KEY;
  const credential = secret ? await readSessionCredential(request, secret) : null;
  if (!credential) return redirect("/login?returnTo=%2Favailability");
  const params = new URL(request.url).searchParams;
  const requestedBusinessId = params.get("businessId") || "";
  const requestedStaffId = params.get("staffId") || "";
  const empty = {
    businesses: [] as Business[],
    selectedBusinessId: "",
    staff: [] as StaffMember[],
    selectedStaffId: "",
    timeOff: [] as TimeOff[],
    holidays: [] as Holiday[],
    error: null as string | null,
  };
  try {
    const businessResult = await fetchPlatform<BusinessList>("/staff-availability/businesses", credential);
    if (!businessResult || !Array.isArray(businessResult.items)) throw new Error("The business list response was invalid.");
    const businesses = businessResult.items;
    if (!businesses.length) {
      return { ...empty, businesses, error: null as string | null };
    }
    const selectedBusiness = businesses.find((item) => item.id === requestedBusinessId) || businesses[0];
    const businessPath = "/businesses/" + encodeURIComponent(selectedBusiness.id);
    const [staffResult, holidayResult] = await Promise.all([
      fetchPlatform<StaffList>(businessPath + "/staff-availability", credential),
      fetchPlatform<HolidayList>(businessPath + "/holidays", credential),
    ]);
    if (!Array.isArray(staffResult.items) || !Array.isArray(holidayResult.items)) {
      throw new Error("The staff availability response was invalid.");
    }
    const staff = staffResult.items;
    const selectedStaff = staff.find((item) => item.staff_id === requestedStaffId) || staff[0] || null;
    let timeOff: TimeOff[] = [];
    if (selectedStaff) {
      const result = await fetchPlatform<TimeOffList>(
        businessPath + "/staff/" + encodeURIComponent(selectedStaff.staff_id) + "/time-off",
        credential,
      );
      if (!Array.isArray(result.items)) throw new Error("The staff time-off response was invalid.");
      timeOff = result.items;
    }
    return {
      businesses,
      selectedBusinessId: selectedBusiness.id,
      staff,
      selectedStaffId: selectedStaff?.staff_id || "",
      timeOff,
      holidays: holidayResult.items,
      error: null as string | null,
    };
  } catch (error) {
    if (error instanceof AvailabilityApiError && error.status === 401) {
      return redirect("/login?reason=expired&returnTo=%2Favailability");
    }
    return {
      ...empty,
      error: error instanceof AvailabilityApiError
        ? safeApiMessage(error)
        : error instanceof Error && error.message.includes("not configured")
          ? error.message
          : safeApiMessage(error),
    };
  }
}

function blankWeek(): DayEditor[] {
  return DAYS.map(() => ({ enabled: false, opensAt: "09:00", closesAt: "17:00" }));
}
function editorWeek(schedule: WeeklyWindow[]): DayEditor[] {
  const days = blankWeek();
  for (const window of schedule) {
    if (window.weekday >= 0 && window.weekday <= 6) {
      days[window.weekday] = {
        enabled: true,
        opensAt: window.opens_at.slice(0, 5),
        closesAt: window.closes_at.slice(0, 5),
      };
    }
  }
  return days;
}

function businessDateTimeToUtc(value: string, timezone: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(value);
  if (!match) throw new Error("Enter a valid start and end date/time.");
  const target = match.slice(1).map(Number);
  const [year, month, day, hour, minute] = target;
  const targetAsUtc = Date.UTC(year, month - 1, day, hour, minute);
  const formatter = new Intl.DateTimeFormat("en-US", {
    timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  });
  const partsAt = (instant: number) => {
    const parts = formatter.formatToParts(new Date(instant));
    const get = (key: string) => Number(parts.find((part) => part.type === key)?.value);
    return { year: get("year"), month: get("month"), day: get("day"), hour: get("hour"), minute: get("minute"), second: get("second") };
  };
  const offsets = new Set<number>();
  for (const hours of [-48, -24, 0, 24, 48]) {
    const instant = targetAsUtc + hours * 60 * 60 * 1000;
    const local = partsAt(instant);
    offsets.add(Date.UTC(local.year, local.month - 1, local.day, local.hour, local.minute, local.second) - instant);
  }
  const matches = [...offsets]
    .map((offset) => targetAsUtc - offset)
    .filter((instant) => {
      const local = partsAt(instant);
      return local.year === year && local.month === month && local.day === day
        && local.hour === hour && local.minute === minute && local.second === 0;
    })
    .sort((a, b) => a - b);
  if (!matches.length) {
    throw new Error("That date/time does not exist in " + timezone + " because of a daylight-saving clock change.");
  }
  // During a repeated fall-back hour, choose the first occurrence consistently.
  return new Date(matches[0]).toISOString();
}

function dateTimeLabel(value: string, timezone: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Date unavailable";
  try {
    return new Intl.DateTimeFormat(undefined, {
      timeZone: timezone, year: "numeric", month: "short", day: "numeric",
      hour: "numeric", minute: "2-digit", timeZoneName: "short",
    }).format(date);
  } catch {
    return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
  }
}

async function mutateAvailability(path: string, method: "PUT" | "POST" | "DELETE", body?: unknown) {
  const response = await fetch("/api/staff-availability", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, method, ...(body === undefined ? {} : { body }) }),
  });
  const payload = await response.json().catch(() => ({})) as { detail?: unknown };
  if (!response.ok) {
    throw new AvailabilityApiError(
      response.status,
      typeof payload.detail === "string" ? payload.detail : "Request failed (" + response.status + ").",
    );
  }
  return payload;
}

export default function AvailabilityRoute({ loaderData }: Route.ComponentProps) {
  const revalidator = useRevalidator();
  const [tab, setTab] = useState<Tab>("schedule");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [noticeError, setNoticeError] = useState(false);
  const selectedBusiness = loaderData.businesses.find((item) => item.id === loaderData.selectedBusinessId);
  const selectedStaff = loaderData.staff.find((item) => item.staff_id === loaderData.selectedStaffId);
  const [scheduleMode, setScheduleMode] = useState<StaffMember["schedule_mode"]>(selectedStaff?.schedule_mode || "inherit_business_hours");
  const [week, setWeek] = useState<DayEditor[]>(() => editorWeek(selectedStaff?.weekly_schedule || []));
  const [timeOffStart, setTimeOffStart] = useState("");
  const [timeOffEnd, setTimeOffEnd] = useState("");
  const [timeOffReason, setTimeOffReason] = useState("");
  const [holidayDate, setHolidayDate] = useState("");
  const [holidayName, setHolidayName] = useState("");

  useEffect(() => {
    setScheduleMode(selectedStaff?.schedule_mode || "inherit_business_hours");
    setWeek(editorWeek(selectedStaff?.weekly_schedule || []));
  }, [selectedStaff?.staff_id, selectedStaff?.schedule_mode, selectedStaff?.weekly_schedule]);

  async function saveSchedule(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedBusiness || !selectedStaff) return;
    setBusy(true); setNotice(""); setNoticeError(false);
    try {
      const weekly_schedule = scheduleMode === "custom"
        ? week.flatMap((day, weekday) => day.enabled
          ? [{ weekday, opens_at: day.opensAt, closes_at: day.closesAt }]
          : [])
        : [];
      await mutateAvailability(
        "/businesses/" + encodeURIComponent(selectedBusiness.id) + "/staff/" + encodeURIComponent(selectedStaff.staff_id) + "/availability",
        "PUT",
        { schedule_mode: scheduleMode, weekly_schedule },
      );
      setNotice("Weekly availability saved for " + selectedStaff.display_name + ".");
      await revalidator.revalidate();
    } catch (error) {
      setNotice(safeApiMessage(error)); setNoticeError(true);
    } finally { setBusy(false); }
  }

  async function createTimeOff(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedBusiness || !selectedStaff) return;
    setBusy(true); setNotice(""); setNoticeError(false);
    try {
      const starts_at = businessDateTimeToUtc(timeOffStart, selectedBusiness.timezone);
      const ends_at = businessDateTimeToUtc(timeOffEnd, selectedBusiness.timezone);
      if (Date.parse(ends_at) <= Date.parse(starts_at)) throw new Error("The time-off end must be after its start.");
      await mutateAvailability(
        "/businesses/" + encodeURIComponent(selectedBusiness.id) + "/staff/" + encodeURIComponent(selectedStaff.staff_id) + "/time-off",
        "POST",
        { starts_at, ends_at, reason: timeOffReason.trim() || null },
      );
      setTimeOffStart(""); setTimeOffEnd(""); setTimeOffReason("");
      setNotice("Time off added for " + selectedStaff.display_name + ".");
      await revalidator.revalidate();
    } catch (error) {
      setNotice(error instanceof Error ? error.message : safeApiMessage(error)); setNoticeError(true);
    } finally { setBusy(false); }
  }

  async function removeTimeOff(record: TimeOff) {
    if (!selectedBusiness || !selectedStaff) return;
    setBusy(true); setNotice(""); setNoticeError(false);
    try {
      await mutateAvailability(
        "/businesses/" + encodeURIComponent(selectedBusiness.id) + "/staff/" + encodeURIComponent(selectedStaff.staff_id) + "/time-off/" + encodeURIComponent(record.id),
        "DELETE",
      );
      setNotice("Time-off entry cancelled.");
      await revalidator.revalidate();
    } catch (error) {
      setNotice(safeApiMessage(error)); setNoticeError(true);
    } finally { setBusy(false); }
  }

  async function createHoliday(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedBusiness) return;
    setBusy(true); setNotice(""); setNoticeError(false);
    try {
      await mutateAvailability(
        "/businesses/" + encodeURIComponent(selectedBusiness.id) + "/holidays",
        "POST",
        { holiday_date: holidayDate, name: holidayName.trim() },
      );
      setHolidayDate(""); setHolidayName("");
      setNotice("Business holiday saved.");
      await revalidator.revalidate();
    } catch (error) {
      setNotice(safeApiMessage(error)); setNoticeError(true);
    } finally { setBusy(false); }
  }

  async function removeHoliday(holiday: Holiday) {
    if (!selectedBusiness) return;
    setBusy(true); setNotice(""); setNoticeError(false);
    try {
      await mutateAvailability(
        "/businesses/" + encodeURIComponent(selectedBusiness.id) + "/holidays/" + encodeURIComponent(holiday.id),
        "DELETE",
      );
      setNotice("Holiday removed from the active calendar.");
      await revalidator.revalidate();
    } catch (error) {
      setNotice(safeApiMessage(error)); setNoticeError(true);
    } finally { setBusy(false); }
  }

  function updateDay(index: number, patch: Partial<DayEditor>) {
    setWeek((current) => current.map((day, dayIndex) => dayIndex === index ? { ...day, ...patch } : day));
  }

  return (
    <main className="workspace-shell availability-page">
      <header className="workspace-heading">
        <div>
          <p className="eyebrow">Tenant workspace · Team planning</p>
          <h1>Staff availability</h1>
          <p className="workspace-description">Keep weekly shifts, individual leave, and business closure dates aligned with appointment booking.</p>
        </div>
        <div className="workspace-actions workspace-segmented-control" role="group" aria-label="Workspace shortcuts">
          <Link className="secondary-button" to="/dashboard">Overview</Link>
          <button className="secondary-button" type="button" onClick={() => revalidator.revalidate()} disabled={busy || revalidator.state !== "idle"}>Refresh</button>
        </div>
      </header>

      {loaderData.error ? (
        <section className="card availability-error" role="alert">
          <span className="availability-icon" aria-hidden="true">!</span>
          <div><h2>Availability workspace unavailable</h2><p>{loaderData.error}</p>
            {loaderData.error.toLowerCase().includes("owner") || loaderData.error.toLowerCase().includes("api key")
              ? <Link className="primary-button" to="/login?returnTo=%2Favailability">Sign in with work email</Link>
              : <Link className="secondary-button" to="/dashboard">Return to overview</Link>}
          </div>
        </section>
      ) : loaderData.businesses.length === 0 ? (
        <section className="card availability-error">
          <span className="availability-icon" aria-hidden="true">i</span>
          <div><h2>No business to manage</h2><p>Complete business onboarding before configuring staff availability.</p><Link className="primary-button" to="/onboarding">Open onboarding</Link></div>
        </section>
      ) : (
        <>
          <section className="card availability-context">
            <Form method="get" key={loaderData.selectedBusinessId + ":" + loaderData.selectedStaffId} className="availability-context-form">
              <label>Business
                <select name="businessId" defaultValue={loaderData.selectedBusinessId}>
                  {loaderData.businesses.map((business) => <option key={business.id} value={business.id}>{business.name}</option>)}
                </select>
              </label>
              <label>Staff member
                <select name="staffId" defaultValue={loaderData.selectedStaffId} disabled={loaderData.staff.length === 0}>
                  {loaderData.staff.map((staff) => <option key={staff.staff_id} value={staff.staff_id}>{staff.display_name}</option>)}
                </select>
              </label>
              <button className="secondary-button" type="submit">Load selection</button>
            </Form>
            {selectedBusiness && <p className="availability-timezone">Business time zone <strong>{selectedBusiness.timezone}</strong></p>}
          </section>

          <section className="availability-tabs" aria-label="Availability management">
            <button type="button" className={tab === "schedule" ? "availability-tab active" : "availability-tab"} onClick={() => setTab("schedule")}>Weekly schedules</button>
            <button type="button" className={tab === "time-off" ? "availability-tab active" : "availability-tab"} onClick={() => setTab("time-off")}>Staff time off <span>{loaderData.timeOff.length}</span></button>
            <button type="button" className={tab === "holidays" ? "availability-tab active" : "availability-tab"} onClick={() => setTab("holidays")}>Business holidays <span>{loaderData.holidays.length}</span></button>
          </section>

          {notice && <p className={noticeError ? "notice error-notice availability-notice" : "notice availability-notice"} role={noticeError ? "alert" : "status"}>{notice}</p>}

          {tab === "schedule" && (
            <section className="card availability-panel">
              <div className="availability-panel-heading">
                <div><p className="eyebrow">Individual working hours</p><h2>Weekly schedule</h2><p>Each enabled day defines one availability window in the business time zone.</p></div>
                {selectedStaff && <span className="availability-person">{selectedStaff.display_name}</span>}
              </div>
              {!selectedStaff ? (
                <div className="empty-state"><strong>No active staff members</strong><p>Add staff through business onboarding before configuring schedules.</p><Link className="empty-state-link" to="/onboarding">Open onboarding</Link></div>
              ) : (
                <form className="availability-form" onSubmit={saveSchedule}>
                  <label className="availability-mode">Schedule mode
                    <select value={scheduleMode} onChange={(event) => setScheduleMode(event.target.value as StaffMember["schedule_mode"])} disabled={busy}>
                      <option value="inherit_business_hours">Inherit business hours</option>
                      <option value="custom">Custom staff hours</option>
                    </select>
                  </label>
                  {scheduleMode === "inherit_business_hours" ? (
                    <p className="availability-hint">This staff member follows the business weekly hours. No separate staff schedule is applied.</p>
                  ) : (
                    <div className="availability-week">
                      {DAYS.map((day, index) => (
                        <div className={week[index].enabled ? "availability-day enabled" : "availability-day"} key={day}>
                          <label className="availability-day-toggle">
                            <input type="checkbox" checked={week[index].enabled} onChange={(event) => updateDay(index, { enabled: event.target.checked })} disabled={busy} />
                            <span>{day}</span>
                          </label>
                          <label>Opens
                            <input type="time" value={week[index].opensAt} onChange={(event) => updateDay(index, { opensAt: event.target.value })} disabled={busy || !week[index].enabled} />
                          </label>
                          <label>Closes
                            <input type="time" value={week[index].closesAt} onChange={(event) => updateDay(index, { closesAt: event.target.value })} disabled={busy || !week[index].enabled} />
                          </label>
                        </div>
                      ))}
                    </div>
                  )}
                  {scheduleMode === "custom" && !week.some((day) => day.enabled) && <p className="availability-warning">No days are enabled. Saving this custom schedule makes the staff member unavailable for booking.</p>}
                  <div className="availability-form-footer"><p className="helper">Overnight windows are supported. Opening and closing times must differ.</p><button className="primary-button" type="submit" disabled={busy}>{busy ? "Saving…" : "Save weekly schedule"}</button></div>
                </form>
              )}
            </section>
          )}

          {tab === "time-off" && (
            <section className="availability-grid">
              <div className="card availability-panel">
                <div className="availability-panel-heading"><div><p className="eyebrow">Individual unavailability</p><h2>Scheduled time off</h2><p>Active leave records for the selected staff member.</p></div></div>
                {!selectedStaff ? <div className="empty-state"><strong>Select a staff member</strong><p>Choose a staff member above to review their leave.</p></div>
                  : loaderData.timeOff.length === 0 ? <div className="empty-state"><strong>No active time off</strong><p>Time-off entries will appear here once added.</p></div>
                  : <div className="availability-record-list">{loaderData.timeOff.map((record) => (
                    <article className="availability-record" key={record.id}>
                      <div><strong>{dateTimeLabel(record.starts_at, selectedBusiness?.timezone || "UTC")}</strong><span>to {dateTimeLabel(record.ends_at, selectedBusiness?.timezone || "UTC")}</span>{record.reason && <small>{record.reason}</small>}</div>
                      <button className="text-button danger-text-button" type="button" onClick={() => void removeTimeOff(record)} disabled={busy}>Cancel</button>
                    </article>
                  ))}</div>}
              </div>
              <div className="card availability-panel">
                <div className="availability-panel-heading"><div><p className="eyebrow">Block booking</p><h2>Add time off</h2><p>Enter dates and times in the business time zone.</p></div></div>
                {!selectedStaff ? <p className="availability-hint">Select an active staff member before adding time off.</p> : (
                  <form className="availability-form" onSubmit={createTimeOff}>
                    <label>Starts at ({selectedBusiness?.timezone})
                      <input type="datetime-local" value={timeOffStart} onChange={(event) => setTimeOffStart(event.target.value)} required disabled={busy} />
                    </label>
                    <label>Ends at ({selectedBusiness?.timezone})
                      <input type="datetime-local" value={timeOffEnd} onChange={(event) => setTimeOffEnd(event.target.value)} required disabled={busy} />
                    </label>
                    <label>Reason <span className="optional-label">Optional</span>
                      <input type="text" value={timeOffReason} onChange={(event) => setTimeOffReason(event.target.value)} maxLength={500} placeholder="Annual leave, appointment, training…" disabled={busy} />
                    </label>
                    <button className="primary-button" type="submit" disabled={busy || !timeOffStart || !timeOffEnd}>{busy ? "Adding…" : "Add time off"}</button>
                    <p className="helper">Times are converted using the business time zone and stored as UTC. Nonexistent daylight-saving times are rejected.</p>
                  </form>
                )}
              </div>
            </section>
          )}

          {tab === "holidays" && (
            <section className="availability-grid">
              <div className="card availability-panel">
                <div className="availability-panel-heading"><div><p className="eyebrow">Business-wide closures</p><h2>Holiday calendar</h2><p>These dates close routing and block appointment proposals for every staff member.</p></div></div>
                {loaderData.holidays.length === 0 ? <div className="empty-state"><strong>No business holidays configured</strong><p>Add a closure date to prevent bookings on that day.</p></div>
                  : <div className="availability-record-list">{loaderData.holidays.map((holiday) => (
                    <article className="availability-record" key={holiday.id}>
                      <div><strong>{new Intl.DateTimeFormat(undefined, { timeZone: "UTC", dateStyle: "long" }).format(new Date(holiday.holiday_date + "T00:00:00Z"))}</strong><span>{holiday.name}</span></div>
                      <button className="text-button danger-text-button" type="button" onClick={() => void removeHoliday(holiday)} disabled={busy}>Remove</button>
                    </article>
                  ))}</div>}
              </div>
              <div className="card availability-panel">
                <div className="availability-panel-heading"><div><p className="eyebrow">Add a closure</p><h2>Business holiday</h2><p>One active holiday per business-local date.</p></div></div>
                <form className="availability-form" onSubmit={createHoliday}>
                  <label>Date ({selectedBusiness?.timezone})
                    <input type="date" value={holidayDate} onChange={(event) => setHolidayDate(event.target.value)} required disabled={busy} />
                  </label>
                  <label>Holiday name
                    <input type="text" value={holidayName} onChange={(event) => setHolidayName(event.target.value)} required minLength={1} maxLength={160} placeholder="Public holiday, business closure…" disabled={busy} />
                  </label>
                  <button className="primary-button" type="submit" disabled={busy || !holidayDate || !holidayName.trim()}>{busy ? "Saving…" : "Add holiday"}</button>
                </form>
              </div>
            </section>
          )}
          <p className="workspace-footer availability-footer">Changes are applied to future appointment availability. Existing confirmed appointments are not automatically cancelled. Business holidays affect both routing hours and appointment booking.</p>
        </>
      )}
    </main>
  );
}
