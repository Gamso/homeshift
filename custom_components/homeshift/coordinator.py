"""Coordinator for HomeShift integration."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, date, timedelta
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    CONF_CALENDAR_ENTITY,
    CONF_HOLIDAY_CALENDAR,
    CONF_DAY_MODE_MAP,
    CONF_THERMOSTAT_MODE_MAP,
    CONF_SCHEDULERS_PER_MODE,
    CONF_OVERRIDE_DURATION,
    CONF_EARLY_SWITCH_MINUTES,
    CONF_MODE_DEFAULT,
    CONF_MODE_WEEKEND,
    CONF_MODE_HOLIDAY,
    CONF_EVENT_MODE_MAP,
    CONF_MODE_ABSENCE,
    DEFAULT_DAY_MODE_MAP,
    DEFAULT_THERMOSTAT_MODE_MAP,
    SCAN_INTERVAL_MINUTES,
    DEFAULT_OVERRIDE_DURATION,
    DEFAULT_EARLY_SWITCH_MINUTES,
    DEFAULT_MODE_DEFAULT,
    DEFAULT_MODE_WEEKEND,
    DEFAULT_MODE_HOLIDAY,
    DEFAULT_EVENT_MODE_MAP,
    DEFAULT_MODE_ABSENCE,
    EVENT_NONE,
    CONF_CHAUFFAGE_SCHEDULES,
    ISSUE_SCHEDULER_CLIMATES,
    get_localized_defaults,
    parse_key_value_map,
)

from .auto_start_stop import AutoStartStopManager
from .chauffage import (
    CHAUFFAGE_DOMAIN,
    async_get_schedules,
    chauffage_loaded,
    control_switches,
    drives_climate,
)
from .cover_manager import CoverManager

_LOGGER = logging.getLogger(__name__)

# Midday threshold for determining morning vs afternoon half-days
MIDDAY_HOUR = 13

# Persistent storage
STORAGE_VERSION = 1
STORAGE_KEY = f"{__name__}.state"


def _parse_event_dt(start_str: str, fallback_tzinfo: Any) -> datetime | None:
    """Parse an ISO datetime string (from calendar.get_events) into a datetime.

    Handles timezone-aware strings like '2026-03-07T14:00:00+01:00',
    naive strings like '2026-03-07T14:00:00', and date-only '2026-03-07'.
    When fallback_tzinfo (the local time zone) is provided, a naive value is
    read in it and an aware one is converted to it: the coordinator compares
    wall-clock times with their zone stripped, so an event reported in UTC
    ('...T08:00:00Z', 9:00 in Paris in winter) must not be read as 8:00.
    Returns None for unparseable values.
    """
    if not start_str:
        return None
    try:
        dt = datetime.fromisoformat(str(start_str))
        if fallback_tzinfo is not None:
            dt = dt.replace(tzinfo=fallback_tzinfo) if dt.tzinfo is None else dt.astimezone(fallback_tzinfo)
        return dt
    except (ValueError, TypeError):
        return None


type HomeShiftConfigEntry = ConfigEntry[HomeShiftCoordinator]


class HomeShiftCoordinator(DataUpdateCoordinator):
    """Class to manage fetching HomeShift data."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize."""
        # Merge config_entry.data with config_entry.options so that values saved
        # via the options flow (stored in entry.options) take precedence.
        _config = {**entry.data, **entry.options}
        # Localized defaults — used as fallback when a key is absent from the entry
        _loc = get_localized_defaults(hass)

        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=SCAN_INTERVAL_MINUTES),
        )
        self.entry = entry

        # Parse day mode map (InternalKey:DisplayValue, ...) — same pattern as thermostat
        day_map_str = _config.get(CONF_DAY_MODE_MAP, _loc.get(CONF_DAY_MODE_MAP, DEFAULT_DAY_MODE_MAP))
        self._day_mode_map: dict[str, str] = self.parse_day_mode_map(day_map_str)
        self._day_modes: list[str] = list(self._day_mode_map.values())
        self._day_mode: str = self._day_modes[0] if self._day_modes else "Home"

        self._current_event: str | None = None
        # Day-level event type: persists until midnight so the sensor doesn't
        # flicker back to EVENT_NONE between half-day events.
        # Stored as the matched event keyword (locale-independent) or EVENT_NONE.
        self._today_type: str = EVENT_NONE
        self._today_date: date | None = None
        # True while a calendar cannot be read (missing, unavailable or
        # unknown): the day mode is then kept rather than recomputed from an
        # absence of events. Tracked to warn once per outage, not every poll.
        self._calendar_unreadable: bool = False
        # When the current outage was first seen, shown on the card.
        self._calendar_unreadable_since: datetime | None = None
        # Day today's cover schedule was computed for, and whether it was
        # computed while the calendar was unreadable (from a day mode that may
        # still change once the calendar answers, so computed again then).
        self._cover_schedule_date: date | None = None
        self._cover_schedule_provisional: bool = False
        # Manual override duration (minutes) — mutable at runtime via number entity
        override_raw = _config.get(CONF_OVERRIDE_DURATION, DEFAULT_OVERRIDE_DURATION)
        try:
            self._override_duration_minutes: int = int(override_raw or 0)
        except (ValueError, TypeError):
            self._override_duration_minutes = DEFAULT_OVERRIDE_DURATION
        # Early switch: number of minutes to pre-activate a timed event before its start
        early_raw = _config.get(CONF_EARLY_SWITCH_MINUTES, DEFAULT_EARLY_SWITCH_MINUTES)
        try:
            self._early_switch_minutes: int = int(early_raw or 0)
        except (ValueError, TypeError):
            self._early_switch_minutes = DEFAULT_EARLY_SWITCH_MINUTES
        # Whether both durations above came back from storage. An entry saved
        # by a version that did not store them leaves that to the number
        # entities, which are only added after the first refresh.
        self.durations_restored: bool = False
        # Manual override: blocks auto-update until this datetime
        self._override_until: datetime | None = None
        # True when the absence mode currently active was picked by hand.
        # Absence freezes automatic updates indefinitely, which is what you
        # want from a manual "I'm away, don't touch anything" switch — but not
        # from a calendar event mapped to absence, which would leave the
        # integration frozen for good once the event ends.
        self._absence_is_manual: bool = False
        # Predicted next automatic mode change
        self._next_mode: str | None = None
        self._next_mode_at: datetime | None = None
        # Start of the event the next change anticipates (early switch), or
        # None when the change happens at its own time
        self._next_event_start: datetime | None = None
        # Last prediction logged at INFO — the prediction is recomputed every
        # poll, so only an actual change is worth a line in the log.
        self._last_logged_prediction: tuple[str | None, datetime | None] | None = None

        # Parse thermostat mode map (InternalKey:DisplayValue, ...)
        thermostat_map_str = _config.get(CONF_THERMOSTAT_MODE_MAP, _loc.get(CONF_THERMOSTAT_MODE_MAP, DEFAULT_THERMOSTAT_MODE_MAP))
        self._thermostat_mode_map = self.parse_thermostat_mode_map(thermostat_map_str)
        self._thermostat_modes = list(self._thermostat_mode_map.values())
        self._thermostat_mode: str = self._thermostat_modes[0] if self._thermostat_modes else "Off"

        # Applies one mode at a time. Each run sends several service calls and
        # waits for them: two overlapping runs (a mode picked by hand, then
        # corrected at once, or the poll changing it meanwhile) interleaved
        # theirs, and left the switches of both modes on.
        self._apply_lock = asyncio.Lock()
        # Switches per day mode that could not be set (unavailable, or a failed
        # call): set as soon as they answer, see _async_retry_mode_switches
        # (persisted).
        self._pending_switches: set[str] = set()

        # Mode mapping configuration — values are day mode keys, resolved to display names
        _mode_default_key = _config.get(CONF_MODE_DEFAULT, _loc.get(CONF_MODE_DEFAULT, DEFAULT_MODE_DEFAULT))
        _mode_weekend_key = _config.get(CONF_MODE_WEEKEND, _loc.get(CONF_MODE_WEEKEND, DEFAULT_MODE_WEEKEND))
        _mode_holiday_key = _config.get(CONF_MODE_HOLIDAY, _loc.get(CONF_MODE_HOLIDAY, DEFAULT_MODE_HOLIDAY))
        _mode_absence_key = _config.get(CONF_MODE_ABSENCE, _loc.get(CONF_MODE_ABSENCE, DEFAULT_MODE_ABSENCE))
        self._mode_default = self._day_mode_map.get(_mode_default_key, _mode_default_key)
        self._mode_weekend = self._day_mode_map.get(_mode_weekend_key, _mode_weekend_key)
        self._mode_holiday = self._day_mode_map.get(_mode_holiday_key, _mode_holiday_key)
        self._mode_absence = self._day_mode_map.get(_mode_absence_key, _mode_absence_key)
        # event_mode_map: event keyword (lowercase) → day mode display name
        raw_event_map = self.parse_event_mode_map(_config.get(CONF_EVENT_MODE_MAP, _loc.get(CONF_EVENT_MODE_MAP, DEFAULT_EVENT_MODE_MAP)))
        # Values in raw_event_map are keys (e.g. "home", "remote") — resolve to display
        self._event_mode_map: dict[str, str] = {kw: self._day_mode_map.get(mode_key, mode_key) for kw, mode_key in raw_event_map.items()}

        _LOGGER.info(
            "HomeShift coordinator initialized — "
            "calendar=%s, holiday_calendar=%s, scan_interval=%d min | "
            "day_mode_map=%s | "
            "mode_default=%s, mode_weekend=%s, mode_holiday=%s, mode_absence=%s | "
            "thermostat_modes=%s | event_mode_map=%s",
            _config.get(CONF_CALENDAR_ENTITY),
            _config.get(CONF_HOLIDAY_CALENDAR, "(missing)"),
            SCAN_INTERVAL_MINUTES,
            self._day_mode_map,
            self._mode_default,
            self._mode_weekend,
            self._mode_holiday,
            self._mode_absence,
            self._thermostat_modes,
            self._event_mode_map,
        )

        # Persistent storage — used to restore modes after HA restart
        self._store: Store = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry.entry_id}")

        # Control switches of ha-chauffage HomeShift turned off in the Off
        # thermostat mode, turned back on when leaving it (persisted).
        self._chauffage_paused: list[str] = []
        # Scheduler schedules listed in the open repair (see _update_climate_schedules_issue);
        # None until checked once: the repair may come from before a reload.
        self._climate_schedules_issue: list[str] | None = None

        # Cover heat-protection and native daily cover open/close schedule
        self._cover_manager = CoverManager(hass, entry)

        # One-shot timer scheduled to fire at _next_mode_at; None when no timer is pending
        self._cancel_next_mode_timer: Callable[[], None] | None = None

        # One-shot timers so the daily cover open/close (and heat protection's
        # forecast check tied to open time) fire exactly on time instead of
        # waiting for the next periodic poll; None when no timer is pending.
        self._cancel_cover_open_timer: Callable[[], None] | None = None
        self._cancel_cover_close_timer: Callable[[], None] | None = None

        # Climate auto start/stop switches, set at each mode change and at
        # the start and end of their comfort ranges.
        self._auto_start_stop = AutoStartStopManager(
            hass,
            _config,
            lambda: self.thermostat_mode_key,
            self.async_update_listeners,
        )

    @property
    def _config(self) -> dict:
        """Return merged config: entry.data overridden by entry.options."""
        return {**self.entry.data, **self.entry.options}

    async def async_restore_state(self) -> None:
        """Restore persisted day_mode and thermostat_mode from storage.

        Called once during setup, before the first coordinator refresh, so that
        the coordinator starts with the last-known modes instead of the defaults.
        """
        try:
            stored = await self._store.async_load()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not load persisted state: %s", err)
            return

        if not stored:
            _LOGGER.debug("No persisted state found, using configured defaults")
            return

        day_mode_key = stored.get("day_mode_key")
        if day_mode_key and day_mode_key in self._day_mode_map:
            resolved = self._day_mode_map[day_mode_key]
            _LOGGER.info(
                "Restoring persisted day_mode: key=%s -> '%s'", day_mode_key, resolved
            )
            self._day_mode = resolved

        if "absence_is_manual" in stored:
            self._absence_is_manual = bool(stored["absence_is_manual"])
        else:
            # Payload written before this flag existed: absence could only
            # persist if it had been selected by hand, so assume it was.
            self._absence_is_manual = self._day_mode == self._mode_absence

        # Needed by the first refresh: without the early switch, a restart
        # while an event is pre-activated dropped its mode, then took it back.
        try:
            self._override_duration_minutes = max(0, int(stored["override_duration_minutes"]))
            self._early_switch_minutes = max(0, int(stored["early_switch_minutes"]))
            self.durations_restored = True
        except (KeyError, TypeError, ValueError):
            _LOGGER.debug("No stored durations, left to the number entities")

        # A manual override survives a restart: without it, the first sync
        # after the reboot would overwrite the mode picked by hand.
        override_until = dt_util.parse_datetime(str(stored.get("override_until") or ""))
        if override_until is not None and override_until > dt_util.now():
            _LOGGER.info("Restoring manual override until %s", override_until.isoformat())
            self._override_until = override_until

        paused = stored.get("chauffage_paused")
        if isinstance(paused, list):
            self._chauffage_paused = [switch for switch in paused if isinstance(switch, str)]

        pending = stored.get("pending_switches")
        if isinstance(pending, list):
            self._pending_switches = {switch for switch in pending if isinstance(switch, str)}

        thermostat_mode_key = stored.get("thermostat_mode_key")
        if thermostat_mode_key and thermostat_mode_key in self._thermostat_mode_map:
            resolved = self._thermostat_mode_map[thermostat_mode_key]
            _LOGGER.info(
                "Restoring persisted thermostat_mode: key=%s -> '%s'",
                thermostat_mode_key,
                resolved,
            )
            self._thermostat_mode = resolved

    async def _async_save_state(self) -> None:
        """Persist the current mode keys, the absence flag, the manual override and both durations."""
        try:
            await self._store.async_save(
                {
                    "day_mode_key": self.day_mode_key,
                    "thermostat_mode_key": self.thermostat_mode_key,
                    "absence_is_manual": self._absence_is_manual,
                    "override_until": self._override_until.isoformat() if self._override_until else None,
                    "override_duration_minutes": self._override_duration_minutes,
                    "early_switch_minutes": self._early_switch_minutes,
                    "chauffage_paused": self._chauffage_paused,
                    "pending_switches": sorted(self._pending_switches),
                }
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not persist coordinator state: %s", err)

    @callback
    def _schedule_next_mode_timer(self) -> None:
        """Schedule (or reschedule) a one-shot timer to fire at _next_mode_at.

        Cancels any previously pending timer, then schedules a new one if
        _next_mode_at is set. When the timer fires, async_sync_calendar() is
        called so the mode change happens on time rather than waiting for the
        next 5-minute poll.
        """
        # Cancel any in-flight timer from a previous update
        if self._cancel_next_mode_timer is not None:
            self._cancel_next_mode_timer()
            self._cancel_next_mode_timer = None

        if self._next_mode_at is None:
            return

        # Snapshot the scheduled time — the callback uses this for logging because
        # self._next_mode_at may be updated by a later coordinator run before the
        # timer fires.
        fire_at = self._next_mode_at

        @callback
        def _on_timer(_now: datetime) -> None:
            self._cancel_next_mode_timer = None
            _LOGGER.debug("Next-mode timer fired (scheduled for %s), triggering sync", fire_at)
            self.config_entry.async_create_background_task(
                self.hass, self.async_sync_calendar(), f"{DOMAIN} next mode change"
            )

        self._cancel_next_mode_timer = async_track_point_in_time(self.hass, _on_timer, fire_at)
        _LOGGER.debug("Scheduled next-mode timer at %s (predicted mode: %s)", fire_at, self._next_mode)

    @callback
    def async_cancel_next_mode_timer(self) -> None:
        """Cancel the pending next-mode timer, if any.

        Called on integration unload to prevent stale timer callbacks.
        """
        if self._cancel_next_mode_timer is not None:
            self._cancel_next_mode_timer()
            self._cancel_next_mode_timer = None

    @callback
    def _schedule_cover_timers(self) -> None:
        """Schedule one-shot timers so cover open/close fire exactly on time.

        Without this, the daily open/close (and heat protection's proactive
        forecast check, which is tied to open time) would wait for the next
        ~SCAN_INTERVAL_MINUTES poll, firing up to that long after the
        scheduled time. Called whenever today's cover_open_time/
        daily_close_time are (re)computed (see async_compute_daily_schedule).
        If a target time has already passed today (e.g. HA restarted after
        it), the timer fires almost immediately — harmless, since the checks
        it triggers are idempotent no-ops once already handled for the day.
        """
        if self._cancel_cover_open_timer is not None:
            self._cancel_cover_open_timer()
            self._cancel_cover_open_timer = None
        if self._cancel_cover_close_timer is not None:
            self._cancel_cover_close_timer()
            self._cancel_cover_close_timer = None

        now = dt_util.now()

        @callback
        def _on_cover_timer(_now: datetime) -> None:
            self.config_entry.async_create_background_task(
                self.hass, self._async_run_cover_checks(), f"{DOMAIN} cover open/close"
            )

        # On a 'skip' day the covers do not open, but heat protection's
        # window still starts (at the sunrise-based time): fire then instead.
        open_at = self._cover_manager.open_datetime(now) or self._cover_manager.heat_window_start_datetime(now)
        if open_at is not None:
            self._cancel_cover_open_timer = async_track_point_in_time(self.hass, _on_cover_timer, open_at)
            _LOGGER.debug("Scheduled cover open timer at %s", open_at)

        close_at = self._cover_manager.close_datetime(now)
        if close_at is not None:
            self._cancel_cover_close_timer = async_track_point_in_time(self.hass, _on_cover_timer, close_at)
            _LOGGER.debug("Scheduled cover close timer at %s", close_at)

    async def _async_run_cover_checks(self) -> None:
        """Run the daily cover schedule and heat protection checks immediately.

        Called by the precise open/close timers scheduled in
        _schedule_cover_timers, in the same order as the periodic poll
        (daily schedule first, so a heat-protection close isn't undone by
        the group's own open action firing in the same cycle).
        """
        now = dt_util.now()
        await self._cover_manager.async_check_daily_schedule(now)
        await self._cover_manager.async_check_heat_protection(now)
        # The timers fire between polls, so push the new cover state (today's
        # times, the covers left open) to the entities right away instead of
        # letting them show yesterday's until the next poll.
        self.async_update_listeners()

    @callback
    def async_cancel_cover_timers(self) -> None:
        """Cancel the pending cover open/close timers, if any.

        Called on integration unload to prevent stale timer callbacks.
        """
        if self._cancel_cover_open_timer is not None:
            self._cancel_cover_open_timer()
            self._cancel_cover_open_timer = None
        if self._cancel_cover_close_timer is not None:
            self._cancel_cover_close_timer()
            self._cancel_cover_close_timer = None

    def _log_next_mode_prediction(self, context: str) -> None:
        """Log the next-mode prediction: INFO when it changed, DEBUG otherwise.

        This runs on every poll. Logging it at INFO each time buried the log
        under ~300 identical lines a day; a prediction that moved is the part
        worth seeing.
        """
        prediction = (self._next_mode, self._next_mode_at)
        changed = prediction != self._last_logged_prediction
        self._last_logged_prediction = prediction
        next_mode_at = self._next_mode_at.isoformat() if self._next_mode_at else None
        log = _LOGGER.info if changed else _LOGGER.debug
        log(
            "%s | next_mode=%s | next_mode_at=%s",
            context,
            self._next_mode,
            next_mode_at,
        )

    async def _async_refresh_next_mode_prediction(
        self,
        calendar_state,
        now: datetime,
        *,
        context: str,
    ) -> None:
        """Recompute next_mode/next_mode_at, then reschedule the timer and log it."""
        self._next_event_start = None
        self._next_mode, self._next_mode_at = await self._compute_next_mode_change(
            calendar_state, now
        )
        self._schedule_next_mode_timer()
        self._log_next_mode_prediction(context)

    @staticmethod
    def _summarize_events_for_log(events: list[dict], *, limit: int = 5) -> list[dict]:
        """Return a compact, log-friendly view of calendar events."""
        summarized: list[dict] = []
        for event in events[:limit]:
            summarized.append(
                {
                    "summary": event.get("summary", ""),
                    "start": event.get("start", ""),
                    "end": event.get("end", ""),
                }
            )
        if len(events) > limit:
            summarized.append({"more": len(events) - limit})
        return summarized

    @staticmethod
    def parse_day_mode_map(raw: str) -> dict[str, str]:
        """Parse 'Key1:Display1, Key2:Display2' into an ordered dict.

        Keys are internal English identifiers; values are display texts.
        """
        return parse_key_value_map(raw)

    @staticmethod
    def parse_event_mode_map(raw: str) -> dict[str, str]:
        """Parse 'Event1:ModeKey1, Event2:ModeKey2' into a dict.

        Returns a case-insensitive-lookup dict (keys are lowered).
        """
        return parse_key_value_map(raw, lower_keys=True)

    @staticmethod
    def parse_thermostat_mode_map(raw: str) -> dict[str, str]:
        """Parse 'Key1:Display1, Key2:Display2' into an ordered dict.

        Keys are internal English identifiers (case preserved).
        Values are display texts used in UI and as scheduler tags.
        """
        return parse_key_value_map(raw)

    @property
    def day_mode_map(self) -> dict[str, str]:
        """Return the full day mode map (internal_key -> display_value)."""
        return self._day_mode_map

    @property
    def day_modes(self) -> list[str]:
        """Return configured day mode display values."""
        return self._day_modes

    @property
    def day_mode_key(self) -> str | None:
        """Return the internal key (e.g. 'Work', 'Remote') for the current day mode."""
        for key, display in self._day_mode_map.items():
            if display == self._day_mode:
                return key
        return None

    @property
    def thermostat_modes(self) -> list[str]:
        """Return configured thermostat mode display values."""
        return self._thermostat_modes

    @property
    def thermostat_mode_map(self) -> dict[str, str]:
        """Return the full thermostat mode map (internal_key -> display_value)."""
        return self._thermostat_mode_map

    @property
    def day_mode(self) -> str:
        """Return current day mode."""
        return self._day_mode

    @property
    def thermostat_mode(self) -> str:
        """Return current thermostat mode."""
        return self._thermostat_mode

    @property
    def current_event(self) -> str | None:
        """Return current calendar event type."""
        return self._current_event

    @property
    def override_duration_minutes(self) -> int:
        """Return the current override duration in minutes (0 = disabled)."""
        return self._override_duration_minutes

    @property
    def override_until(self) -> datetime | None:
        """Return the datetime when the manual override expires, or None."""
        return self._override_until

    @property
    def next_mode_predicted(self) -> str | None:
        """Predicted day mode at the next automatic change."""
        return self._next_mode

    @property
    def next_mode_at(self) -> datetime | None:
        """Timestamp when the next automatic day mode change is expected."""
        return self._next_mode_at

    @property
    def next_event_start(self) -> datetime | None:
        """Return when the event anticipated by the next change starts, or None."""
        return self._next_event_start

    @property
    def cover_manager(self) -> CoverManager:
        """The cover manager: heat protection and the daily open/close schedule."""
        return self._cover_manager

    @property
    def cover_open_time(self) -> str | None:
        """Today's computed cover opening time (HH:MM), or None if not configured."""
        return self._cover_manager.cover_open_time

    @property
    def cover_open_trigger(self) -> str | None:
        """What produced today's opening time: 'elevation', 'sunrise', 'earliest', 'fixed' or None."""
        return self._cover_manager.daily_open_trigger

    @property
    def cover_close_time(self) -> str | None:
        """Today's computed daily cover closing time (HH:MM), or None if not configured."""
        return self._cover_manager.daily_close_time

    @property
    def covers_left_open(self) -> dict[str, str]:
        """Covers tonight's close had to skip, as {cover: window sensor}."""
        return self._cover_manager.covers_left_open

    @property
    def covers_left_open_date(self) -> date | None:
        """The day the skipped-cover list was last established."""
        return self._cover_manager.covers_left_open_date

    @property
    def cover_close_trigger(self) -> str | None:
        """What produced today's closing time: 'sunset' or 'elevation'."""
        return self._cover_manager.daily_close_trigger

    @property
    def managed_covers(self) -> list[str]:
        """Every cover HomeShift moves (daily schedule and heat protection)."""
        return self._cover_manager.managed_covers()

    @property
    def auto_start_stop(self) -> AutoStartStopManager:
        """The climate auto start/stop switches HomeShift drives."""
        return self._auto_start_stop

    def covers_inhibited(self, now: datetime) -> dict[str, datetime | None]:
        """The covers currently taken out of the automation, as {cover: end or None}."""
        return self._cover_manager.inhibitions(now)

    async def async_inhibit_covers(self, covers: list[str], until: datetime | None) -> None:
        """Take covers out of the automation until `until` (None: until resumed)."""
        await self._cover_manager.async_inhibit(covers, until)
        self.async_update_listeners()

    async def async_resume_covers(self, covers: list[str] | None = None) -> None:
        """Hand covers (all of them when None) back to the automation."""
        await self._cover_manager.async_resume(covers)
        self.async_update_listeners()

    def is_heat_protection_active(self, now: datetime) -> bool | None:
        """Return whether cover heat protection conditions are currently met.

        Delegates to CoverManager. Returns None when not configured or sensor unavailable.
        """
        return self._cover_manager.is_heat_protection_active(now)

    def set_override_duration_minutes(self, minutes: int) -> None:
        """Update the override duration (called by the number entity)."""
        self._override_duration_minutes = max(0, int(minutes))
        _LOGGER.info(
            "Override duration updated: %d min",
            self._override_duration_minutes,
        )

    @property
    def early_switch_minutes(self) -> int:
        """Return the early switch advance time in minutes (0 = disabled)."""
        return self._early_switch_minutes

    def set_early_switch_minutes(self, minutes: int) -> None:
        """Update the early switch duration (called by the number entity)."""
        self._early_switch_minutes = max(0, int(minutes))
        _LOGGER.info(
            "Early switch duration updated: %d min",
            self._early_switch_minutes,
        )

    async def async_save_durations(self) -> None:
        """Store the durations just set from their number entity."""
        self.durations_restored = True
        await self._async_save_state()

    def _resolve_day_mode_display(self, mode: str) -> str | None:
        """Resolve a day mode value to its display string.

        Accepts either:
        - A display value (e.g. 'Télétravail') — returned as-is.
        - An internal key (e.g. 'remote', 'Remote') — resolved to its display value.

        Returns None if no match is found.
        """
        if mode in self._day_modes:
            return mode
        mode_lower = mode.lower()
        for key, display in self._day_mode_map.items():
            if key.lower() == mode_lower:
                return display
        return None

    async def _async_follow_mode_change(self, now: datetime, reason: str) -> None:
        """Recompute today's cover open time after a day-mode change, until the covers opened.

        The schedule is computed once per day, at midnight, from the mode in
        force at that moment — and at midnight the calendar entity can still
        show the event that just ended (or not yet the one that starts): its
        state updates on its own schedule, a few seconds or a poll later. A
        Friday 'Remote' event then gave Saturday the remote opening time. So
        while the morning open has not run, a mode change moves the open time
        with it. Once the covers opened, the day's schedule stays as it is.
        """
        today = now.date()
        if self._cover_schedule_date != today or self._cover_manager.opened_on(today):
            return
        _LOGGER.info(
            "Day mode is now '%s' (%s) before the morning open — recomputing today's cover schedule",
            self.day_mode_key,
            reason,
        )
        await self._cover_manager.async_compute_daily_schedule(now, self.day_mode_key)
        self._schedule_cover_timers()

    async def async_set_day_mode(self, mode: str) -> None:
        """Set day mode manually (from UI select or service call).

        Accepts both the display value (language-specific, e.g. 'Télétravail') and
        the internal key (language-independent, e.g. 'remote' or 'Remote').
        """
        resolved = self._resolve_day_mode_display(mode)
        if resolved is None:
            _LOGGER.warning(
                "Manual change ignored: day_mode '%s' does not match any" " configured display value or internal key." " Configured modes: %s | keys: %s",
                mode,
                self._day_modes,
                list(self._day_mode_map.keys()),
            )
            return
        old_mode = self._day_mode
        self._day_mode = resolved
        self._absence_is_manual = resolved == self._mode_absence
        # Activate override to block automatic changes for the configured duration
        override_minutes = self._override_duration_minutes
        if override_minutes > 0:
            self._override_until = dt_util.now() + timedelta(minutes=override_minutes)
            _LOGGER.info(
                "Manual change: day_mode '%s' -> '%s' (key=%s) | override active for %d min (until %s)",
                old_mode,
                resolved,
                self.day_mode_key,
                override_minutes,
                self._override_until.strftime("%H:%M:%S"),
            )
        else:
            self._override_until = None
            _LOGGER.info("Manual change: day_mode '%s' -> '%s' (key=%s)", old_mode, resolved, self.day_mode_key)
        await self.async_refresh_schedulers()
        if self._day_mode != old_mode:
            now = dt_util.now()
            await self._async_follow_mode_change(now, "manual mode change")
        # The prediction compares the coming modes with the current one, and
        # waits for the override to end: even the same mode picked again moves
        # it. Left alone, it would stay wrong until the next poll.
        now = dt_util.now()
        await self._async_refresh_next_mode_prediction(
            self._readable_calendar_state(now),
            now,
            context="Next-mode prediction updated after a manual change",
        )
        # Rebuild and broadcast the full data dict so downstream sensors pick up
        # the new day_mode and override_until immediately (rather than stale data).
        self.async_set_updated_data(self._build_result())
        await self._async_save_state()

    @property
    def thermostat_mode_key(self) -> str | None:
        """Return the internal key (e.g. 'Off', 'Heating') for the current thermostat mode.

        This is the language-independent identifier used for automation and
        service calls regardless of the configured display language.
        """
        for key, display in self._thermostat_mode_map.items():
            if display == self._thermostat_mode:
                return key
        return None

    def _resolve_thermostat_display(self, mode: str) -> str | None:
        """Resolve a thermostat mode value to its display string.

        Accepts either:
        - A display value (e.g. 'Chauffage') — returned as-is.
        - An internal key (e.g. 'heating', 'Heating') — resolved to its display value.

        Returns None if no match is found.
        """
        if mode in self._thermostat_modes:
            return mode
        mode_lower = mode.lower()
        for key, display in self._thermostat_mode_map.items():
            if key.lower() == mode_lower:
                return display
        return None

    async def async_set_thermostat_mode(self, mode: str) -> None:
        """Set thermostat mode manually (from UI select or service call).

        Accepts both the display value (language-specific, e.g. 'Chauffage') and
        the internal key (language-independent, e.g. 'heating' or 'Heating').
        """
        resolved = self._resolve_thermostat_display(mode)
        if resolved is None:
            _LOGGER.warning(
                "Manual change ignored: thermostat_mode '%s' does not match any" " configured display value or internal key." " Configured modes: %s | keys: %s",
                mode,
                self._thermostat_modes,
                list(self._thermostat_mode_map.keys()),
            )
            return
        old_mode = self._thermostat_mode
        self._thermostat_mode = resolved
        _LOGGER.info(
            "Manual change: thermostat_mode '%s' -> '%s' (key=%s)",
            old_mode,
            resolved,
            self.thermostat_mode_key,
        )
        await self.async_refresh_schedulers()
        await self._auto_start_stop.async_apply(force=True)
        self.async_set_updated_data(self._build_result())
        await self._async_save_state()

    async def _async_apply_chauffage(self) -> None:
        """Bring ha-chauffage in line with the day mode and the thermostat mode.

        Off pauses every thermostat ha-chauffage schedules (its Control switch
        off) and turns its climate off. Any other mode activates the schedule
        chosen for the day mode and that thermostat mode, then resumes the
        thermostats HomeShift paused: ha-chauffage puts each on its slot.
        A thermostat paused by hand stays paused.
        """
        table: dict[str, dict[str, str]] = self._config.get(CONF_CHAUFFAGE_SCHEDULES) or {}
        if not any((row or {}).values() for row in table.values()):
            return
        if not chauffage_loaded(self.hass):
            _LOGGER.warning("ha-chauffage is not loaded: its schedule is left as it is")
            return

        thermostat_key = (self.thermostat_mode_key or "").lower()
        switches = control_switches(self.hass)
        if thermostat_key == "off":
            to_pause = [
                switch for switch in switches.values()
                if (state := self.hass.states.get(switch)) is not None and state.state == STATE_ON
            ]
            if to_pause:
                _LOGGER.info("Thermostat Off: pausing ha-chauffage on %s", sorted(to_pause))
                await self._async_switch("turn_off", sorted(to_pause))
                self._chauffage_paused = sorted(set(self._chauffage_paused) | set(to_pause))
                await self._async_save_state()
            for climate_id in sorted(switches):
                await self._async_set_climate_hvac_mode(climate_id, "off")
            return

        schedule = (table.get(self.day_mode_key or "") or {}).get(thermostat_key)
        if schedule:
            info = await async_get_schedules(self.hass)
            if info and info.get("rules_choice"):
                _LOGGER.warning(
                    "ha-chauffage has activation rules (they chose '%s'): they may activate "
                    "another schedule than HomeShift's",
                    info.get("rules_choice"),
                )
            if info is None or info.get("active_schedule") != schedule:
                _LOGGER.info(
                    "Activating ha-chauffage schedule '%s' (day mode %s, thermostat mode %s)",
                    schedule, self.day_mode_key, thermostat_key,
                )
                try:
                    await self.hass.services.async_call(
                        CHAUFFAGE_DOMAIN, "activate_schedule", {"schedule": schedule}, blocking=True
                    )
                except (HomeAssistantError, vol.Invalid) as err:
                    _LOGGER.warning("chauffage.activate_schedule failed for '%s': %s", schedule, err)
        else:
            _LOGGER.debug(
                "No ha-chauffage schedule for day mode %s and thermostat mode %s",
                self.day_mode_key, thermostat_key,
            )

        if self._chauffage_paused:
            _LOGGER.info("Resuming ha-chauffage on %s", self._chauffage_paused)
            await self._async_switch("turn_on", list(self._chauffage_paused))
            self._chauffage_paused = []
            await self._async_save_state()

    async def _async_set_climate_hvac_mode(self, climate_id: str, hvac_mode: str) -> None:
        """Set a climate's HVAC mode, unless it is already there or cannot be."""
        state = self.hass.states.get(climate_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            _LOGGER.debug("Climate %s unavailable, HVAC mode not set", climate_id)
            return
        if state.state == hvac_mode:
            return
        supported = state.attributes.get("hvac_modes")
        if supported is not None and hvac_mode not in supported:
            _LOGGER.debug("Climate %s does not support HVAC mode '%s'", climate_id, hvac_mode)
            return
        _LOGGER.info("Thermostat '%s': %s -> %s", self._thermostat_mode, climate_id, hvac_mode)
        try:
            await self.hass.services.async_call(
                "climate",
                "set_hvac_mode",
                {"entity_id": climate_id, "hvac_mode": hvac_mode},
                blocking=True,
            )
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.warning("climate.set_hvac_mode failed for %s: %s", climate_id, err)

    async def async_update_data(self) -> dict:
        """Public entry point for fetching data (delegates to _async_update_data).

        Exposed so that tests can call this without accessing a protected member.
        """
        return await self._async_update_data()

    async def _async_update_data(self) -> dict:
        """Fetch data from calendar and determine current mode.

        This runs periodically every 5 minutes. It checks the current
        calendar state and auto-updates day_mode unless mode is absence.
        This handles half-day events naturally: a timed calendar event is only
        active during its time window.
        """
        now = dt_util.now()
        calendar_entity = self._config.get(CONF_CALENDAR_ENTITY)
        _LOGGER.debug(
            "Calendar sync started at %s (entity=%s, current mode=%s)",
            now.strftime("%Y-%m-%d %H:%M:%S"),
            calendar_entity,
            self._day_mode,
        )

        calendar_state = self.hass.states.get(calendar_entity) if calendar_entity else None
        unreadable = self._unreadable_calendars(calendar_entity, calendar_state)
        self._log_calendar_readability(unreadable)

        # Reset day-level event type at midnight (new calendar day)
        today = now.date()
        if today != self._today_date:
            _LOGGER.info("New calendar day (%s), resetting today_type", today)
            self._today_type = EVENT_NONE
            self._today_date = today

        mode_key_before = self.day_mode_key
        if not unreadable:
            await self._async_apply_calendar(calendar_entity, calendar_state, now)
        if self._pending_switches and self.day_mode_key == mode_key_before:
            await self._async_retry_mode_switches()

        # Compute today's native daily cover open/close times using TODAY's
        # day mode — resolved just above, since a midnight mode change (e.g.
        # Sunday 'Home' -> Monday 'Work') must be applied before this runs,
        # not after — then schedule precise timers so open/close fire exactly
        # on time. The covers do not wait for the calendar: with it unreadable
        # (still loading at boot, CalDAV down) the schedule is computed from
        # the mode kept so far, and computed again once the calendar answers.
        if self._cover_schedule_date != today or (self._cover_schedule_provisional and not unreadable):
            await self._cover_manager.async_compute_daily_schedule(now, self.day_mode_key)
            self._schedule_cover_timers()
            self._cover_schedule_date = today
            self._cover_schedule_provisional = bool(unreadable)
        elif self.day_mode_key != mode_key_before:
            await self._async_follow_mode_change(now, "automatic mode change")

        # Compute when and to what mode the next automatic change is expected
        await self._async_refresh_next_mode_prediction(
            None if unreadable else calendar_state,
            now,
            context=(
                "Next-mode fallback: calendar entity unavailable"
                if unreadable
                else "Next-mode prediction updated"
            ),
        )

        # The repair about Scheduler schedules follows the configuration, not
        # only the mode changes: it is raised after a restart, and cleared
        # once the schedules are off the list.
        self._check_climate_schedules()

        # Climate auto start/stop: written at the first run; otherwise only a
        # switch whose wanted state changed is, so a flip by hand holds until
        # the next transition.
        await self._auto_start_stop.async_apply()

        # Drop the inhibitions that ran out, so the covers concerned are back
        # in the actions below and the Covers Inhibited sensor stops listing them.
        await self._cover_manager.async_prune_inhibitions(now)

        # Native daily cover open/close schedule — runs first so the morning
        # group open is never undone by a heat-protection action that fires
        # at the same cover_open_time (the heat-protected cover is typically
        # also a member of the daily-schedule cover group).
        await self._cover_manager.async_check_daily_schedule(now)

        # Cover heat protection — close covers if temperature exceeds threshold in window
        await self._cover_manager.async_check_heat_protection(now)

        return self._build_result()

    def _readable_calendar_state(self, now: datetime):
        """Return the calendar entity's state, or None while a calendar cannot be read."""
        calendar_entity = self._config.get(CONF_CALENDAR_ENTITY)
        calendar_state = self.hass.states.get(calendar_entity) if calendar_entity else None
        if self._unreadable_calendars(calendar_entity, calendar_state):
            return None
        return calendar_state

    def _unreadable_calendars(self, calendar_entity: str | None, calendar_state) -> list[str]:
        """Return a description of each calendar that cannot be read right now.

        A calendar that is missing, unavailable or unknown says nothing about
        today: reading it as "no event" would switch a remote-work day to
        work (and cancel a calendar absence) for as long as the outage
        lasts, then switch back. The mode is kept instead.
        """
        unreadable: list[str] = []
        if not calendar_entity:
            unreadable.append("no calendar entity configured")
        elif calendar_state is None:
            unreadable.append(f"'{calendar_entity}' not found in Home Assistant states")
        elif calendar_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            unreadable.append(f"'{calendar_entity}' is {calendar_state.state}")

        holiday_calendar = self._config.get(CONF_HOLIDAY_CALENDAR)
        if holiday_calendar:
            holiday_state = self.hass.states.get(holiday_calendar)
            if holiday_state is None:
                unreadable.append(f"holiday calendar '{holiday_calendar}' not found in Home Assistant states")
            elif holiday_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                unreadable.append(f"holiday calendar '{holiday_calendar}' is {holiday_state.state}")
        return unreadable

    def _log_calendar_readability(self, unreadable: list[str]) -> None:
        """Warn once when a calendar becomes unreadable, and once when it recovers."""
        if unreadable:
            log = _LOGGER.warning if not self._calendar_unreadable else _LOGGER.debug
            log(
                "Calendar unreadable (%s) — keeping day mode '%s' until it answers again",
                "; ".join(unreadable),
                self._day_mode,
            )
        elif self._calendar_unreadable:
            _LOGGER.info("Calendars readable again, resuming automatic mode changes")
        if unreadable and not self._calendar_unreadable:
            self._calendar_unreadable_since = dt_util.now()
        elif not unreadable:
            self._calendar_unreadable_since = None
        self._calendar_unreadable = bool(unreadable)

    @property
    def calendar_error(self) -> dict | None:
        """Return when the calendars became unreadable, or None while they answer."""
        if not self._calendar_unreadable or self._calendar_unreadable_since is None:
            return None
        return {"since": self._calendar_unreadable_since.isoformat()}

    async def _async_apply_calendar(self, calendar_entity: str, calendar_state, now: datetime) -> None:
        """Read the running event and switch the day mode automatically."""
        _LOGGER.debug(
            "Calendar '%s' -> state=%s | event='%s' | start=%s end=%s",
            calendar_entity,
            calendar_state.state,
            calendar_state.attributes.get("message", ""),
            calendar_state.attributes.get("start_time", ""),
            calendar_state.attributes.get("end_time", ""),
        )

        # Determine current event from calendar
        self._current_event = None
        today_type = EVENT_NONE
        mapped_event_running = False

        # Right at an event's end (midnight for an all-day event) the
        # calendar entity can still report it for a few seconds: its state
        # updates on its own schedule. An event already over is no longer
        # today's, so it must not set the new day's mode.
        event_end = _parse_event_dt(calendar_state.attributes.get("end_time", ""), now.tzinfo)
        event_over = calendar_state.state == "on" and event_end is not None and event_end <= now
        if event_over:
            _LOGGER.debug(
                "Calendar '%s' still reports '%s', which ended at %s — ignored",
                calendar_entity,
                calendar_state.attributes.get("message", ""),
                event_end,
            )

        if calendar_state.state == "on" and not event_over:
            event_message = calendar_state.attributes.get("message", "")

            if event_message:
                self._current_event = event_message

                # Match event message against configured event keywords (case-insensitive)
                matched_keyword: str | None = None
                for kw in self._event_mode_map:
                    if kw in event_message.lower():
                        matched_keyword = kw
                        break
                if matched_keyword is None:
                    # The entity shows a single event. With an unmapped one
                    # (a birthday, all day) overlapping a mapped one (remote
                    # work, 9:00-18:00), the mapped one must still win.
                    matched_keyword = await self._async_running_mapped_keyword(calendar_entity, now)
                mapped_event_running = matched_keyword is not None
                today_type = matched_keyword if matched_keyword is not None else event_message
                # Persist the day-level type once a known event is seen for today
                if today_type != EVENT_NONE:
                    self._today_type = today_type

        # Early switch: unless an event mapped to a mode is running, check if a
        # timed (non-all-day) one starts within the early window. An unmapped
        # event (a birthday, all day) sets no mode, so it holds nothing back —
        # the prediction announces the early switch during it as well.
        if not mapped_event_running and self._early_switch_minutes > 0:
            early_end = now + timedelta(minutes=self._early_switch_minutes)
            early_events = await self._async_get_upcoming_events(calendar_entity, now, early_end)
            now_naive = self._to_naive(now)
            early_end_naive = self._to_naive(early_end)
            for event in early_events:
                if self._is_all_day_event(event):
                    continue
                start_dt = _parse_event_dt(event.get("start", ""), now.tzinfo)
                if start_dt is None:
                    continue
                start_naive = self._to_naive(start_dt)
                # Only pre-activate events that actually start within (now, early_end]
                if not now_naive < start_naive <= early_end_naive:
                    continue
                summary = str(event.get("summary", ""))
                early_keyword = next((kw for kw in self._event_mode_map if kw in summary.lower()), None)
                if early_keyword is not None:
                    today_type = early_keyword
                    _LOGGER.info(
                        "Early switch: pre-activating event '%s' (starts within %d min)",
                        summary,
                        self._early_switch_minutes,
                    )
                    break

        # Auto-update mode (skip if absence was selected by hand, or a manual
        # override is active)
        if self._day_mode == self._mode_absence and self._absence_is_manual:
            _LOGGER.debug(
                "Periodic check: auto-update skipped, absence mode selected manually ('%s')",
                self._day_mode,
            )
        elif self._override_until is not None and now < self._override_until:
            remaining = int((self._override_until - now).total_seconds() / 60) + 1
            _LOGGER.debug(
                "Periodic check: auto-update skipped, manual override active for ~%d more min",
                remaining,
            )
        else:
            if self._override_until is not None:
                _LOGGER.info(
                    "Manual override expired at %s, resuming automatic mode changes",
                    self._override_until.strftime("%H:%M:%S"),
                )
                self._override_until = None
            new_mode = self._determine_mode(today_type, is_holiday=await self._async_holiday_past_its_end(now))
            if new_mode and new_mode != self._day_mode and new_mode in self._day_modes:
                _LOGGER.info(
                    "Auto mode change: day_mode '%s' -> '%s' (event=%s)",
                    self._day_mode,
                    new_mode,
                    self._current_event,
                )
                self._day_mode = new_mode
                # Automatic absence (a calendar event mapped to it) must not
                # freeze the integration the way a manual one does.
                self._absence_is_manual = False
                await self.async_refresh_schedulers()
                await self._async_save_state()
            else:
                _LOGGER.debug(
                    "Periodic check: day_mode unchanged ('%s') | event=%s",
                    self._day_mode,
                    self._current_event,
                )

    async def _async_holiday_past_its_end(self, now: datetime) -> bool | None:
        """Return whether today is a holiday when the holiday entity lags, None when it can be trusted.

        Right after midnight the entity can still report yesterday's holiday:
        its state updates on its own schedule. Trusting it kept the holiday
        mode until the next poll. Today may be a holiday of its own (December
        25 and 26), so the calendar itself is asked.
        """
        holiday_calendar = self._config.get(CONF_HOLIDAY_CALENDAR, "")
        holiday_state = self.hass.states.get(holiday_calendar) if holiday_calendar else None
        if holiday_state is None or holiday_state.state != "on":
            return None
        holiday_end = _parse_event_dt(holiday_state.attributes.get("end_time", ""), now.tzinfo)
        if holiday_end is None or holiday_end > now:
            return None
        events = await self._async_get_upcoming_events(holiday_calendar, now, now + timedelta(minutes=1))
        still_holiday = self._is_calendar_active_at_time(
            self._to_naive(now), self._prepare_events(events, now.tzinfo), None
        )
        _LOGGER.debug(
            "Holiday calendar '%s' still reports '%s', which ended at %s — holiday now: %s",
            holiday_calendar,
            holiday_state.attributes.get("message", ""),
            holiday_end,
            still_holiday,
        )
        return still_holiday

    async def _async_running_mapped_keyword(self, calendar_entity: str, now: datetime) -> str | None:
        """Return the keyword of an event running at `now` that maps to a day mode, or None.

        Asks calendar.get_events for the events overlapping `now`: the
        calendar entity's own state only reports one of them.
        """
        events = await self._async_get_upcoming_events(calendar_entity, now, now + timedelta(minutes=1))
        now_naive = self._to_naive(now)
        for event in events:
            start = _parse_event_dt(event.get("start", ""), now.tzinfo)
            end = _parse_event_dt(event.get("end", ""), now.tzinfo)
            if start is None or end is None or not self._to_naive(start) <= now_naive < self._to_naive(end):
                continue
            summary = str(event.get("summary", "")).lower()
            for kw in self._event_mode_map:
                if kw in summary:
                    _LOGGER.debug(
                        "Calendar '%s' shows an unmapped event; '%s' also runs now and maps to a mode",
                        calendar_entity,
                        event.get("summary", ""),
                    )
                    return kw
        return None

    def _build_result(self) -> dict:
        """Build the data dict returned by the coordinator."""
        return {
            "today_type": self._today_type,
            "current_event": self._current_event,
            "day_mode": self._day_mode,
            "day_mode_key": self.day_mode_key,
            "thermostat_mode": self._thermostat_mode,
            "thermostat_mode_key": self.thermostat_mode_key,
            "override_until": self._override_until.isoformat() if self._override_until else None,
            "next_mode_predicted": self._next_mode,
            "next_mode_at": self._next_mode_at.isoformat() if self._next_mode_at else None,
        }

    async def _async_get_upcoming_events(self, calendar_entity: str, start: datetime, end: datetime) -> list[dict]:
        """Fetch calendar events in [start, end] via the calendar.get_events service.

        Returns a list of event dicts (keys include 'start', 'end', 'summary').
        Returns an empty list if the service is unavailable or the call fails.
        """
        try:
            result = await self.hass.services.async_call(
                "calendar",
                "get_events",
                {
                    "entity_id": calendar_entity,
                    "start_date_time": start.isoformat(),
                    "end_date_time": end.isoformat(),
                },
                blocking=True,
                return_response=True,
            )
            entity_data = result.get(calendar_entity) if isinstance(result, dict) else None
            if isinstance(entity_data, dict):
                events = entity_data.get("events", [])
                if isinstance(events, list):
                    valid_events = [e for e in events if isinstance(e, dict)]
                    if _LOGGER.isEnabledFor(logging.DEBUG):
                        # Summarizing builds a list per call — only worth it
                        # when the record will actually be emitted.
                        _LOGGER.debug(
                            "calendar.get_events returned %d event(s) for '%s' between %s and %s: %s",
                            len(valid_events),
                            calendar_entity,
                            start,
                            end,
                            self._summarize_events_for_log(valid_events),
                        )
                    return valid_events
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("calendar.get_events failed for '%s': %s", calendar_entity, err)
        return []

    @staticmethod
    def _is_all_day_event(event: dict) -> bool:
        """Return True if the event from calendar.get_events is an all-day event.

        All-day events have a date-only 'start' value (no 'T' time separator).
        """
        return "T" not in str(event.get("start", ""))

    @staticmethod
    def _to_naive(dt: datetime) -> datetime:
        """Strip tzinfo for mixed-timezone-safe comparisons."""
        return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt

    def _prepare_events(self, events: list[dict], ref_tzinfo) -> list[tuple]:
        """Parse each event once into (start_naive, end_naive, mode, all_day).

        _mode_at_time() is evaluated for every inflection point of the next
        seven days, so parsing the ISO strings and lowercasing the summaries
        inside it meant redoing that work once per candidate per event.
        `mode` is the day mode the event maps to, or None when its summary
        matches no configured keyword.
        """
        prepared: list[tuple] = []
        for event in events:
            start_dt = _parse_event_dt(event.get("start", ""), ref_tzinfo)
            end_dt = _parse_event_dt(event.get("end", ""), ref_tzinfo)
            summary = str(event.get("summary", "")).lower()
            mode = next(
                (mode for kw, mode in self._event_mode_map.items() if kw in summary),
                None,
            )
            prepared.append(
                (
                    self._to_naive(start_dt) if start_dt is not None else None,
                    self._to_naive(end_dt) if end_dt is not None else None,
                    mode,
                    self._is_all_day_event(event),
                )
            )
        return prepared

    def _prepare_active_event(self, state) -> tuple[datetime, datetime, str | None] | None:
        """Parse a calendar entity's running event once: (start, end, mode).

        Returns None when the calendar is off or its window is unparseable.
        Times are naive, as reported by the calendar entity's attributes.
        """
        if state is None or state.state != "on":
            return None
        try:
            start = datetime.strptime(state.attributes.get("start_time", ""), "%Y-%m-%d %H:%M:%S")
            end = datetime.strptime(state.attributes.get("end_time", ""), "%Y-%m-%d %H:%M:%S")
        except (ValueError, TypeError):
            return None
        message = str(state.attributes.get("message", "")).lower()
        mode = next(
            (mode for kw, mode in self._event_mode_map.items() if kw in message),
            None,
        )
        return start, end, mode

    def _mode_at_time(
        self,
        at: datetime,
        prepared_events: list[tuple],
        active_event: tuple[datetime, datetime, str | None] | None,
        prepared_holidays: list[tuple],
        active_holiday: tuple[datetime, datetime, str | None] | None,
    ) -> tuple[str | None, datetime | None]:
        """Determine what day mode would be active at `at`, and the event start it anticipates.

        The second value is the (naive) start of the event when the early
        switch decides the mode, None otherwise.

        Takes the pre-parsed views built by _prepare_events() /
        _prepare_active_event(), and checks (in priority order):
        1. Events (from get_events) that are active at `at`
        2. The currently running calendar event, if it still covers `at`
        3. Early switch — a timed event starting just after `at`
        4. Weekend / holiday / default fallback
        """
        at_naive = self._to_naive(at)

        # 1. Events returned by get_events
        for start, end, mode, _all_day in prepared_events:
            if start is None or end is None:
                continue
            if start <= at_naive < end and mode is not None:
                return mode, None

        # 2. Currently running event (may not appear in the get_events response,
        #    which can return only future starts)
        if active_event is not None:
            start, end, mode = active_event
            if start <= at_naive < end and mode is not None:
                return mode, None

        # 3. Early switch — timed event starts within early_switch_minutes after `at`
        if self._early_switch_minutes > 0:
            early_delta = timedelta(minutes=self._early_switch_minutes)
            for start, _end, mode, all_day in prepared_events:
                if all_day or start is None or mode is None:
                    continue
                if start - early_delta <= at_naive < start:
                    return mode, start

        # 4. No active mapped event → weekend / holiday / default
        is_holiday = self._is_calendar_active_at_time(at_naive, prepared_holidays, active_holiday)
        return self._determine_mode(EVENT_NONE, at_time=at, is_holiday=is_holiday), None

    def _is_calendar_active_at_time(
        self,
        at_naive: datetime,
        prepared_events: list[tuple],
        active_event: tuple[datetime, datetime, str | None] | None,
    ) -> bool:
        """Return True when a calendar is active at `at_naive`.

        Used for future-mode prediction: combines the calendar entity's running
        event with the future events fetched via calendar.get_events.
        """
        if active_event is not None:
            start, end, _mode = active_event
            if start <= at_naive < end:
                return True

        for start, end, _mode, _all_day in prepared_events:
            if start is None or end is None:
                continue
            if start <= at_naive < end:
                return True

        return False

    async def _compute_next_mode_change(self, calendar_state, now: datetime) -> tuple[str | None, datetime | None]:
        """Estimate the next automatic day-mode change: (predicted_mode, when).

        General algorithm — handles any number of events per day:
        1. Fetch all events over the next 2 days via calendar.get_events.
        2. Build inflection points: every event start/end + midnight boundaries.
        3. For each inflection point (chronological), compute the active mode.
        4. Return the first point where the mode differs from the current mode.

        A mode picked by hand delays all of this: nothing changes before its
        override ends, and an absence picked by hand lasts until the user ends it.
        """
        if self._day_mode == self._mode_absence and self._absence_is_manual:
            return self._day_mode, None

        calendar_entity = self._config.get(CONF_CALENDAR_ENTITY, "")
        now_naive = self._to_naive(now)

        # Fetch events for the next 7 days so that early-week runs always
        # find the upcoming weekend (worst case: Monday → Saturday = 5 days).
        end_window = (now + timedelta(days=7)).replace(hour=0, minute=0, second=0, microsecond=0)
        upcoming = await self._async_get_upcoming_events(calendar_entity, now, end_window)
        holiday_calendar = self._config.get(CONF_HOLIDAY_CALENDAR, "")
        holiday_state = self.hass.states.get(holiday_calendar) if holiday_calendar else None
        holiday_upcoming = (
            await self._async_get_upcoming_events(holiday_calendar, now, end_window)
            if holiday_calendar
            else []
        )
        _LOGGER.debug(
            "Predicting next mode from now=%s | current_mode=%s | work_events=%d | holiday_calendar=%s | holiday_state=%s | holiday_events=%d | early_switch=%d",
            now,
            self._day_mode,
            len(upcoming),
            holiday_calendar or None,
            holiday_state.state if holiday_state is not None else None,
            len(holiday_upcoming),
            self._early_switch_minutes,
        )
        if holiday_state is not None:
            _LOGGER.debug(
                "Holiday calendar '%s' -> state=%s | event='%s' | start=%s end=%s",
                holiday_calendar,
                holiday_state.state,
                holiday_state.attributes.get("message", ""),
                holiday_state.attributes.get("start_time", ""),
                holiday_state.attributes.get("end_time", ""),
            )

        # Collect candidate inflection points (all strictly after now)
        candidates: set[datetime] = set()

        # Midnight boundaries for the next 7 days
        for d in range(1, 8):
            midnight = (now + timedelta(days=d)).replace(hour=0, minute=0, second=0, microsecond=0)
            candidates.add(midnight)

        # End of the currently active event (calendar_state uses "YYYY-MM-DD HH:MM:SS" format)
        if calendar_state is not None and calendar_state.state == "on":
            end_str = calendar_state.attributes.get("end_time", "")
            try:
                end_naive = datetime.strptime(end_str, "%Y-%m-%d %H:%M:%S")
                if end_naive > now_naive:
                    candidates.add(end_naive.replace(tzinfo=now.tzinfo))
            except (ValueError, TypeError):
                pass

        if holiday_state is not None and holiday_state.state == "on":
            end_str = holiday_state.attributes.get("end_time", "")
            try:
                end_naive = datetime.strptime(end_str, "%Y-%m-%d %H:%M:%S")
                if end_naive > now_naive:
                    candidates.add(end_naive.replace(tzinfo=now.tzinfo))
            except (ValueError, TypeError):
                pass

        # Start and end of every upcoming event from get_events (ISO format)
        for event in upcoming:
            for time_key in ("start", "end"):
                dt = _parse_event_dt(event.get(time_key, ""), now.tzinfo)
                if dt is not None and self._to_naive(dt) > now_naive:
                    candidates.add(dt)

        for event in holiday_upcoming:
            for time_key in ("start", "end"):
                dt = _parse_event_dt(event.get(time_key, ""), now.tzinfo)
                if dt is not None and self._to_naive(dt) > now_naive:
                    candidates.add(dt)

        # Early switch: for timed events add event_start - early_switch_minutes as candidate
        if self._early_switch_minutes > 0:
            early_delta = timedelta(minutes=self._early_switch_minutes)
            for event in upcoming:
                if self._is_all_day_event(event):
                    continue
                start_dt = _parse_event_dt(event.get("start", ""), now.tzinfo)
                if start_dt is not None:
                    early_dt = start_dt - early_delta
                    if self._to_naive(early_dt) > now_naive:
                        candidates.add(early_dt)

        # Nothing changes while a manual override runs: the mode is set again
        # the moment it ends, then at the inflection points that follow.
        if (override_end := self._override_until) is not None:
            if override_end.tzinfo is not None and now.tzinfo is not None:
                override_end = override_end.astimezone(now.tzinfo)
            override_naive = self._to_naive(override_end)
            if override_naive > now_naive:
                candidates = {candidate for candidate in candidates if self._to_naive(candidate) > override_naive}
                candidates.add(override_end)

        # Parse every event once instead of once per candidate below
        prepared_events = self._prepare_events(upcoming, now.tzinfo)
        prepared_holidays = self._prepare_events(holiday_upcoming, now.tzinfo)
        active_event = self._prepare_active_event(calendar_state)
        active_holiday = self._prepare_active_event(holiday_state)

        # Sort chronologically using naive times to avoid tz comparison errors
        sorted_candidates = sorted(candidates, key=self._to_naive)
        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug(
                "Next-mode candidates (%d): %s",
                len(sorted_candidates),
                [candidate.isoformat() for candidate in sorted_candidates],
            )

        # Walk candidates and return the first that produces a different mode
        current_mode = self._day_mode
        for candidate in sorted_candidates:
            mode_at, event_start = self._mode_at_time(
                candidate,
                prepared_events,
                active_event,
                prepared_holidays,
                active_holiday,
            )
            _LOGGER.debug(
                "Next-mode candidate %s -> mode=%s (current_mode=%s)",
                candidate,
                mode_at,
                current_mode,
            )
            if mode_at != current_mode:
                _LOGGER.debug(
                    "Next-mode first change found at %s -> %s",
                    candidate,
                    mode_at,
                )
                if event_start is not None:
                    self._next_event_start = event_start.replace(tzinfo=now.tzinfo)
                return mode_at, candidate

        # No mode change expected in the window — report the current mode
        # so that the next_mode sensor shows the persisted mode rather than
        # "unknown".  next_mode_at stays None (no specific change time).
        _LOGGER.debug(
            "Next-mode prediction found no change in window; keeping current_mode=%s",
            current_mode,
        )
        return current_mode, None

    def _determine_mode(
        self,
        today_type: str,
        at_time: datetime | None = None,
        is_holiday: bool | None = None,
    ) -> str | None:
        """Determine the appropriate mode based on current state.

        Uses configurable mappings instead of hardcoded values.
        Priority:
        1. Active calendar event matching event_mode_map -> mapped display mode
        2. Weekend -> mode_weekend
        3. Holiday calendar active -> mode_holiday
        4. Default -> mode_default

        at_time: datetime to use for weekday check (defaults to now).
        is_holiday: explicit holiday status override used for future prediction.
        """
        now = at_time if at_time is not None else dt_util.now()
        is_weekend = now.weekday() in [5, 6]

        # Check holiday calendar
        if is_holiday is None:
            holiday_calendar = self._config.get(CONF_HOLIDAY_CALENDAR, "")
            is_holiday = False
            holiday_state = self.hass.states.get(holiday_calendar)
            if holiday_state and holiday_state.state == "on":
                is_holiday = True

        # 1. Check event_mode_map for the current event keyword
        if today_type and today_type != EVENT_NONE:
            mapped_mode = self._event_mode_map.get(today_type.lower())
            if mapped_mode:
                return mapped_mode

        # 2. Weekend
        if is_weekend:
            return self._mode_weekend

        # 3. Holiday
        if is_holiday:
            return self._mode_holiday

        # 4. Default (regular work day)
        return self._mode_default

    async def async_sync_calendar(self) -> None:
        """Check and set day type (called at daily check time and periodically).

        This is the daily check entry point. It triggers a full refresh which
        in turn calls _async_update_data and auto-determines the mode.
        Absence mode is not short-circuited here: _async_update_data already
        leaves the day mode alone in that case, and skipping the whole refresh
        also skipped the cover schedule, the next-mode prediction and the data
        broadcast — and made the homeshift.sync_calendar service silently do
        nothing.
        """
        _LOGGER.debug("Running scheduled day type check")
        await self.async_refresh()

    async def async_refresh_schedulers(self) -> None:
        """Apply the day mode and the thermostat mode: ha-chauffage, then the switches.

        The modes are read once the lock is held, so the last run to go
        through always applies the modes in force.
        """
        async with self._apply_lock:
            await self._async_apply_chauffage()
            await self._async_refresh_mode_switches()

    async def _async_retry_mode_switches(self) -> None:
        """Set the switches the last mode change could not reach, now that some may answer."""
        async with self._apply_lock:
            if any(self._is_reachable(switch) for switch in self._pending_switches):
                await self._async_refresh_mode_switches(only=set(self._pending_switches))

    def _is_reachable(self, entity_id: str) -> bool:
        """Return whether an entity exists and is available: Home Assistant silently skips the others."""
        state = self.hass.states.get(entity_id)
        return state is not None and state.state != STATE_UNAVAILABLE

    async def _async_refresh_mode_switches(self, only: set[str] | None = None) -> None:
        """Turn on the switches of the active day mode, and off those of the others.

        The configuration maps each day mode key to a list of switches (stored
        under CONF_SCHEDULERS_PER_MODE). A switch listed for the active mode
        is never turned off, even if another mode lists it too.

        A Scheduler schedule that sets a climate's temperature, preset or HVAC
        mode is left alone: ha-chauffage schedules the climates now, and the
        two would fight. A repair lists such schedules.

        A switch that is unavailable, or whose call failed, is remembered and
        set on a later poll; `only` restricts the run to those.
        """
        per_mode: dict[str, list[str]] = self._config.get(CONF_SCHEDULERS_PER_MODE, {}) or {}
        listed = {switch for switches in per_mode.values() for switch in switches or []}
        climate_schedules = self._check_climate_schedules()

        if not listed:
            _LOGGER.debug("No switches per day mode configured, skipping refresh")
            return

        mode_key = self.day_mode_key
        to_enable: set[str] = set(per_mode.get(mode_key, []) or []) if mode_key else set()
        to_disable: set[str] = listed - to_enable
        to_enable -= set(climate_schedules)
        to_disable -= set(climate_schedules)
        if only is not None:
            to_enable &= only
            to_disable &= only

        pending = {switch for switch in to_enable | to_disable if not self._is_reachable(switch)}
        to_enable -= pending
        to_disable -= pending

        # Turn off first so two modes' switches are never on together
        if to_disable:
            _LOGGER.info("Turning OFF switches: %s", sorted(to_disable))
            if not await self._async_switch("turn_off", sorted(to_disable)):
                pending |= self._not_in_state(to_disable, STATE_OFF)
        if to_enable:
            _LOGGER.info("Turning ON switches: %s", sorted(to_enable))
            if not await self._async_switch("turn_on", sorted(to_enable)):
                pending |= self._not_in_state(to_enable, STATE_ON)

        if pending != self._pending_switches:
            if pending - self._pending_switches:
                _LOGGER.warning("Switches that could not be set, tried again once they answer: %s", sorted(pending))
            self._pending_switches = pending
            await self._async_save_state()

    def _not_in_state(self, switches: set[str], wanted: str) -> set[str]:
        """Return the switches a failed call did not bring to `wanted`."""
        return {
            switch for switch in switches
            if (state := self.hass.states.get(switch)) is None or state.state != wanted
        }

    def _update_climate_schedules_issue(self, climate_schedules: list[str]) -> None:
        """Raise, or clear, the repair listing the Scheduler schedules left alone."""
        if climate_schedules == self._climate_schedules_issue:
            return
        self._climate_schedules_issue = climate_schedules
        if not climate_schedules:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_SCHEDULER_CLIMATES)
            return
        _LOGGER.warning(
            "Scheduler schedules acting on a climate are no longer switched by HomeShift "
            "(ha-chauffage schedules the climates): %s",
            climate_schedules,
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ISSUE_SCHEDULER_CLIMATES,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_SCHEDULER_CLIMATES,
            translation_placeholders={"schedules": ", ".join(climate_schedules)},
            learn_more_url="https://github.com/Gamso/homeshift/blob/main/docs/en/schedulers.md#coming-from-scheduler",
        )

    def _check_climate_schedules(self) -> list[str]:
        """Return the listed Scheduler schedules acting on a climate, and bring the repair in line.

        An unavailable schedule no longer shows its actions: it keeps the
        place it had in the repair, and nothing is decided while the first
        check cannot read them all. Deleting the repair to raise it again
        would forget that the user ignored it.
        """
        per_mode: dict[str, list[str]] = self._config.get(CONF_SCHEDULERS_PER_MODE, {}) or {}
        climate_schedules: list[str] = []
        unreadable = False
        for switch in sorted({switch for switches in per_mode.values() for switch in switches or []}):
            state = self.hass.states.get(switch)
            if state is None or state.state == STATE_UNAVAILABLE:
                unreadable = True
                if switch in (self._climate_schedules_issue or []):
                    climate_schedules.append(switch)
            elif drives_climate(state):
                climate_schedules.append(switch)
        if climate_schedules or not unreadable or self._climate_schedules_issue is not None:
            self._update_climate_schedules_issue(climate_schedules)
        return climate_schedules

    async def async_open_covers(self) -> None:
        """Open the daily-schedule covers now (button / homeshift.open_covers)."""
        await self._cover_manager.async_open_covers_now()
        self.async_update_listeners()

    async def async_close_covers(self) -> None:
        """Close the daily-schedule covers now (button / homeshift.close_covers)."""
        await self._cover_manager.async_close_covers_now()
        self.async_update_listeners()

    async def _async_switch(self, service: str, entity_ids: list[str]) -> bool:
        """Call switch.turn_on/turn_off and wait for it, logging a failure.

        Blocking, so a failure (a switch deleted, its integration unloaded)
        surfaces here instead of vanishing in a fire-and-forget task, and caught, so it cannot fail the coordinator
        update that triggered the mode change. Returns whether the call
        succeeded.
        """
        try:
            await self.hass.services.async_call("switch", service, {"entity_id": entity_ids}, blocking=True)
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.warning("switch.%s failed for %s: %s", service, entity_ids, err)
            return False
        return True
