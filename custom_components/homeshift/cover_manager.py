"""Cover manager for HomeShift integration.

Handles cover heat-protection (closing covers when it gets too hot) and
the native daily open/close schedule for a cover group and/or individually
configured covers (each optionally paired with a window sensor). Heat protection's
active window is fully derived from the daily schedule's computed open/close
times, so it is inert until the daily schedule is configured.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date, datetime, time as dt_time, timedelta
from typing import TYPE_CHECKING, Any, cast

# astral is a dependency of Home Assistant itself; hassfest forbids listing it
# in the manifest of a custom integration, so it is used here undeclared.
from astral import Observer
from astral.sun import (
    SunDirection,
    elevation as astral_elevation,
    sunrise as astral_sunrise,
    sunset as astral_sunset,
    time_at_elevation as astral_time_at_elevation,
)

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import EventStateChangedData, async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_COVER_ENTITIES,
    CONF_COVER_TEMP_SENSOR,
    CONF_COVER_TEMP_THRESHOLD,
    CONF_COVER_ACTION,
    CONF_COVER_MY_BUTTON,
    DEFAULT_COVER_TEMP_THRESHOLD,
    DEFAULT_COVER_ACTION,
    CONF_COVER_WEATHER_ENTITY,
    CONF_COVER_FORECAST_THRESHOLD,
    DEFAULT_COVER_FORECAST_THRESHOLD,
    CONF_DAILY_COVER_ITEMS,
    CONF_ITEM_COVER,
    CONF_ITEM_WINDOW_SENSOR,
    CONF_ITEM_MY_BUTTON,
    WINDOW_OPEN_STATES,
    WINDOW_CLOSED_STATES,
    CONF_CLOSE_WHEN_WINDOW_SHUTS,
    DEFAULT_CLOSE_WHEN_WINDOW_SHUTS,
    CONF_DAILY_COVER_OPEN_TIME_MAP,
    CONF_DAILY_COVER_CLOSE_ELEVATION,
    CLOSE_TRIGGER_SUNSET,
    CLOSE_TRIGGER_ELEVATION,
    DEFAULT_DAILY_COVER_OPEN_TIME,
    DEFAULT_DAILY_COVER_CLOSE_ELEVATION,
    CONF_DAILY_COVER_OPEN_ELEVATION,
    DEFAULT_DAILY_COVER_OPEN_ELEVATION,
    OPEN_TRIGGER_ELEVATION,
    OPEN_TRIGGER_SUNRISE,
    OPEN_TRIGGER_EARLIEST,
    OPEN_TRIGGER_FIXED,
    CONF_SUNRISE_EARLIEST,
    DEFAULT_SUNRISE_EARLIEST,
    parse_key_value_map,
)

if TYPE_CHECKING:
    from homeassistant.core import Event

_LOGGER = logging.getLogger(__name__)

# Persistent storage — survives HA restarts so a mid-day reboot doesn't lose
# track of which covers this automation already closed today.
STORAGE_VERSION = 1
STORAGE_KEY = f"{__name__}.state"


def is_valid_open_time(value: str) -> bool:
    """Return whether the daily schedule understands an opening time: 'sunrise', 'skip' or a time."""
    value = value.strip().lower()
    return value in ("sunrise", "skip") or _parse_time_str(value) is not None


def _parse_time_str(time_str: str) -> dt_time | None:
    """Parse 'HH:MM' or 'HH:MM:SS' string into a time object.

    Returns None if the string cannot be parsed.
    """
    if not time_str:
        return None
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(time_str, fmt).time()
        except ValueError:
            continue
    return None


def _astral_observer(hass: HomeAssistant) -> Observer:
    """Return an astral observer for the Home Assistant location.

    Built here rather than taken from homeassistant.helpers.sun, which has
    already moved this ground once: get_astral_location, still present, is
    deprecated for removal in 2027.7 and logs a warning naming this
    integration, and its replacement get_astral_observer is too recent to
    exist everywhere. This is exactly what that replacement does, against
    config attributes that have been stable for years.
    """
    return Observer(hass.config.latitude, hass.config.longitude, hass.config.elevation)


def next_sun_datetime(hass: HomeAssistant, attr_name: str) -> datetime | None:
    """Return a sun.sun 'next_*' attribute as a local datetime, or None."""
    sun_state = hass.states.get("sun.sun")
    if sun_state is None:
        return None
    raw = sun_state.attributes.get(attr_name)
    if not raw:
        return None
    try:
        return dt_util.as_local(datetime.fromisoformat(str(raw)))
    except (ValueError, TypeError):
        return None


def sunset_time(hass: HomeAssistant) -> dt_time | None:
    """Return the next sunset's local time-of-day, or None.

    The fallback for the evening close when the configured elevation cannot
    be reached. Reads sun.sun rather than astral so it still answers when the
    location is not usable.
    """
    sunset = next_sun_datetime(hass, "next_setting")
    return sunset.time() if sunset is not None else None


def sunrise_time(hass: HomeAssistant, on_date: date) -> dt_time | None:
    """Return the local time of sunrise on `on_date`, or None.

    Computed from the location with astral rather than read from sun.sun:
    at startup sun.sun may not exist yet, and after today's sunrise its
    next_rising is already tomorrow's. Returns None when the location is not
    usable or the sun does not rise that day (polar latitudes).
    """
    try:
        event = astral_sunrise(_astral_observer(hass), date=on_date)
    except (ValueError, TypeError, AttributeError) as err:
        _LOGGER.debug("No sunrise on %s: %s", on_date, err)
        return None
    return dt_util.as_local(event).time()


def elevation_for_sunset_offset(hass: HomeAssistant, offset_minutes: int, year: int) -> float | None:
    """Return the elevation a fixed sunset offset lands on, averaged over the year.

    Used once, by the v3 -> v4 migration, to carry an entry's retired "close
    N minutes around sunset" setting over to the elevation that reproduces
    it. Averaged over the equinoxes and solstices because the two are not
    exactly equivalent: the gap is under half a degree for the offsets people
    actually use (+-30 min) and widens for the extremes. Rounded to the half
    degree the config flow offers. Returns None when the location cannot be
    resolved.
    """
    observer = _astral_observer(hass)
    elevations: list[float] = []
    for month, day in ((3, 21), (6, 21), (9, 21), (12, 21)):
        try:
            moment = astral_sunset(observer, date(year, month, day)) + timedelta(minutes=offset_minutes)
            elevations.append(astral_elevation(observer, moment))
        except (ValueError, TypeError, AttributeError) as err:
            _LOGGER.debug("No sunset on %s-%s-%s: %s", year, month, day, err)
    if not elevations:
        return None
    return round(sum(elevations) / len(elevations) * 2) / 2


def sun_time_at_elevation(
    hass: HomeAssistant, elevation: float, on_date: date, *, rising: bool = False
) -> dt_time | None:
    """Return the local time the sun reaches `elevation` on `on_date`.

    The setting sun by default, the rising one with `rising=True`.
    `elevation` is in degrees above the horizon, the same scale as the
    'elevation' attribute of sun.sun: 0 is sunset (or sunrise), negative
    values are below it. Returns None when the sun never reaches that
    elevation that day in that direction (polar latitudes, or a positive
    threshold in mid-winter), so callers can fall back to plain sunset or
    sunrise.

    Lives at module level so the config flow can preview the resulting time
    without building a CoverManager.
    """
    try:
        event = astral_time_at_elevation(
            _astral_observer(hass),
            elevation,
            date=on_date,
            direction=SunDirection.RISING if rising else SunDirection.SETTING,
        )
    except (ValueError, TypeError, AttributeError) as err:
        _LOGGER.debug("No sun elevation of %s on %s: %s", elevation, on_date, err)
        return None
    return dt_util.as_local(event).time()


def _parse_stored_datetime(value: str | None) -> datetime | None:
    """Parse an ISO datetime string into an aware datetime. Returns None if unparseable."""
    if not value:
        return None
    parsed = dt_util.parse_datetime(str(value))
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
    return parsed


def _parse_stored_date(value: str | None) -> date | None:
    """Parse an ISO 'YYYY-MM-DD' string into a date. Returns None if unparseable."""
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _forecast_date(item: dict) -> date | None:
    """Return the local date a forecast entry is for, or None when it has no usable 'datetime'."""
    raw = item.get("datetime")
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    return dt_util.as_local(parsed).date() if parsed.tzinfo is not None else parsed.date()


def _is_available(state: State | None) -> bool:
    """Return whether an entity exists and is available: Home Assistant silently skips the others.

    'unknown' counts as available: it is the usual state of a cover that
    reports no position (Somfy RTS) and of a button never pressed.
    """
    return state is not None and state.state != STATE_UNAVAILABLE


class CoverManager:
    """Manages cover heat-protection and the native daily open/close schedule."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self.cover_open_time: str | None = None
        self.daily_close_time: str | None = None
        # Start of heat protection's window on a day the covers do not open
        # by themselves ('skip', or an open time that could not be resolved):
        # the sunrise-based time. Heat protection must not depend on the
        # opening: a skip day (Away) is precisely the day nobody is home to
        # close a south-facing cover by hand.
        self._heat_window_fallback: str | None = None
        # Which trigger produced daily_close_time — CLOSE_TRIGGER_ELEVATION,
        # or CLOSE_TRIGGER_SUNSET when the elevation turned out to be
        # unreachable today. The Cover Close Time sensor reports it, so a
        # fallback night is visible rather than silent.
        self.daily_close_trigger: str | None = None
        # What produced cover_open_time — one of the OPEN_TRIGGER_* values,
        # or None on a day the covers do not open. Reported by the Cover Open
        # Time sensor, for the same reason.
        self.daily_open_trigger: str | None = None
        # The covers tonight's close had to leave up, as {cover: window sensor};
        # the sensor is empty for a cover that was unavailable or whose close failed.
        # Persisted so the warning entity survives a restart, and reset when a
        # new calendar day is computed — not when the window is closed, since
        # the cover stays up until someone acts on it. The one exception is a
        # cover closed later on, behind its shut window
        # (CONF_CLOSE_WHEN_WINDOW_SHUTS) or once it answers again, which drops
        # off the list.
        self.covers_left_open: dict[str, str] = {}
        self.covers_left_open_date: date | None = None
        # The covers left up by the evening close, as {cover: window sensor},
        # still waiting for their window to shut so they can be closed
        # (CONF_CLOSE_WHEN_WINDOW_SHUTS). Unlike covers_left_open it is not
        # reset at midnight: a window shut at 1 a.m. still closes its cover.
        # It is cleared by the next morning open, and only acted on at night
        # (see _is_night), so a window shut the next afternoon on a day the
        # covers do not open ('skip') never lowers the cover.
        self._waiting_for_window: dict[str, str] = {}
        # Heat protection state — whether the heat-protected cover has been
        # closed by this automation today (proactively or reactively). Once
        # closed, it stays closed for the rest of the day: heat protection
        # never reopens it — only the next day's normal open (which resets
        # this flag) or the daily schedule's own unconditional evening close
        # touch the cover again.
        self._heat_closed: bool = False
        self._proactive_checked_date: date | None = None
        # Once-per-day tracking for the native daily open/close schedule
        # (separate cover group from heat protection).
        self._daily_opened_date: date | None = None
        self._daily_closed_date: date | None = None
        # The covers the last scheduled open / close could not move: unavailable
        # at that time, or their call failed. Only these are tried again (see
        # _async_catch_up), so a cover moved since, by hand or by heat
        # protection, is left alone.
        self._missed_opens: set[str] = set()
        self._missed_closes: set[str] = set()
        # Calendar day the schedule was last computed for. Persisted so that a
        # same-day recomputation (an HA restart re-runs the "new day" path with
        # an empty in-memory date) doesn't wrongly rearm heat protection.
        self._schedule_computed_date: date | None = None
        # Covers taken out of the automation by hand, as {cover: end}. An end
        # of None means "until resumed". Persisted: an inhibition is typically
        # meant to last days (a room kept dark), so it must survive restarts.
        # An inhibited cover is left alone by the daily open/close and by heat
        # protection; once the inhibition ends it simply rejoins the next
        # scheduled action — a missed open or close is not caught up. Heat
        # protection is the exception: it stays armed, so a cover released
        # in the middle of a hot day can still be closed by it.
        self._inhibited: dict[str, datetime | None] = {}
        self._store: Store = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry.entry_id}")
        # Serializes the once-per-day actions. They are triggered from several
        # places at once — the precise open/close timers, the periodic poll and
        # every temperature-sensor change — and each guard ("already done
        # today") is only updated after the service call is awaited. Without
        # this lock two overlapping runs both pass the guard and send the
        # command twice: harmless for close_cover, not for stop_cover or a My
        # position button, which would move the cover a second time.
        self._action_lock = asyncio.Lock()

    @property
    def _config(self) -> dict:
        """Return merged config: entry.data overridden by entry.options."""
        return {**self._entry.data, **self._entry.options}

    async def async_restore_state(self) -> None:
        """Restore persisted cover-automation state from storage.

        Called once during setup, before the first check, so a HA restart
        mid-day doesn't lose track of the day's state (e.g. whether the
        heat-protected cover is currently closed, or whether today's daily
        open/close already ran).
        """
        try:
            stored = await self._store.async_load()
        except Exception as err:  # noqa: BLE001 - defensive around storage I/O
            _LOGGER.warning("Cover manager: could not load persisted state: %s", err)
            return

        if not stored:
            return

        self._heat_closed = bool(stored.get("heat_closed", False))
        self._proactive_checked_date = _parse_stored_date(stored.get("proactive_checked_date"))
        self._daily_opened_date = _parse_stored_date(stored.get("daily_opened_date"))
        self._daily_closed_date = _parse_stored_date(stored.get("daily_closed_date"))
        self._schedule_computed_date = _parse_stored_date(stored.get("schedule_computed_date"))
        self._missed_opens = set(stored.get("missed_opens") or [])
        self._missed_closes = set(stored.get("missed_closes") or [])
        stored_left_open = stored.get("covers_left_open")
        self.covers_left_open = dict(stored_left_open) if isinstance(stored_left_open, dict) else {}
        self.covers_left_open_date = _parse_stored_date(stored.get("covers_left_open_date"))
        stored_waiting = stored.get("waiting_for_window")
        if isinstance(stored_waiting, dict):
            self._waiting_for_window = dict(stored_waiting)
        elif "waiting_for_window" not in stored and self._closed_since_last_open():
            # State saved by a version that did not keep the wait: the covers
            # last evening's close left up, if no morning open ran since, are
            # still waiting — so an upgrade on the evening of a blocked close
            # does not silently drop them.
            self._waiting_for_window = dict(self.covers_left_open)
        if self._waiting_for_window:
            _LOGGER.info(
                "Daily cover schedule: covers waiting for their window to shut: %s",
                self._waiting_for_window,
            )
        stored_inhibited = stored.get("inhibited")
        if isinstance(stored_inhibited, dict):
            self._inhibited = {
                str(cover): _parse_stored_datetime(until)
                for cover, until in stored_inhibited.items()
                # An end that no longer parses is dropped rather than turned
                # into "forever": that would keep a cover out of the
                # automation with nothing on screen explaining why.
                if until is None or _parse_stored_datetime(until) is not None
            }

    async def _async_save_state(self) -> None:
        """Persist cover-automation state to storage."""
        try:
            await self._store.async_save(
                {
                    "heat_closed": self._heat_closed,
                    "proactive_checked_date": self._proactive_checked_date.isoformat() if self._proactive_checked_date else None,
                    "daily_opened_date": self._daily_opened_date.isoformat() if self._daily_opened_date else None,
                    "daily_closed_date": self._daily_closed_date.isoformat() if self._daily_closed_date else None,
                    "missed_opens": sorted(self._missed_opens),
                    "missed_closes": sorted(self._missed_closes),
                    "schedule_computed_date": self._schedule_computed_date.isoformat() if self._schedule_computed_date else None,
                    "covers_left_open": self.covers_left_open,
                    "covers_left_open_date": self.covers_left_open_date.isoformat() if self.covers_left_open_date else None,
                    "waiting_for_window": self._waiting_for_window,
                    "inhibited": {
                        cover: until.isoformat() if until else None
                        for cover, until in self._inhibited.items()
                    },
                }
            )
        except Exception as err:  # noqa: BLE001 - defensive around storage I/O
            _LOGGER.warning("Cover manager: could not persist state: %s", err)

    # -- manual inhibition ---------------------------------------------------

    def _heat_cover_entities(self) -> list[str]:
        """Return the heat-protected covers as a list, whatever shape was stored."""
        raw = self._config.get(CONF_COVER_ENTITIES, []) or []
        if isinstance(raw, str):
            return [raw]
        return [entity_id for entity_id in raw if entity_id]

    def managed_covers(self) -> list[str]:
        """Return every cover this integration moves: the daily schedule's, then heat protection's."""
        covers = self._daily_cover_targets()
        for entity_id in self._heat_cover_entities():
            if entity_id not in covers:
                covers.append(entity_id)
        return covers

    def inhibitions(self, now: datetime) -> dict[str, datetime | None]:
        """Return the inhibitions still running at `now`, as {cover: end or None}."""
        return {
            cover: until
            for cover, until in self._inhibited.items()
            if until is None or until > now
        }

    def is_inhibited(self, cover: str, now: datetime) -> bool:
        """Return True when `cover` is currently taken out of the automation."""
        return cover in self.inhibitions(now)

    def _without_inhibited(self, covers: list[str], now: datetime) -> list[str]:
        """Return `covers` minus the ones currently inhibited, logging what was held back."""
        inhibited = self.inhibitions(now)
        held_back = [cover for cover in covers if cover in inhibited]
        if held_back:
            # Debug only: heat protection runs on every poll and every
            # temperature change, which would flood the INFO log.
            _LOGGER.debug("Covers %s are inhibited — left out of the automation", held_back)
        return [cover for cover in covers if cover not in inhibited]

    async def async_inhibit(self, covers: list[str], until: datetime | None) -> None:
        """Take `covers` out of the automation until `until` (None: until resumed).

        Inhibiting an already inhibited cover replaces its end, so the same
        call both starts and extends (or shortens) an inhibition.
        """
        for cover in covers:
            self._inhibited[cover] = until
        _LOGGER.info(
            "Covers %s inhibited until %s",
            covers,
            until.isoformat() if until else "resumed",
        )
        await self._async_save_state()

    async def async_resume(self, covers: list[str] | None = None) -> None:
        """Hand `covers` (all inhibited covers when None) back to the automation."""
        resumed = list(self._inhibited) if covers is None else [c for c in covers if c in self._inhibited]
        if not resumed:
            return
        for cover in resumed:
            del self._inhibited[cover]
        _LOGGER.info("Covers %s handed back to the automation", resumed)
        await self._async_save_state()

    async def async_prune_inhibitions(self, now: datetime) -> bool:
        """Forget the inhibitions that ended before `now`. Returns True if any did."""
        expired = [cover for cover in self._inhibited if cover not in self.inhibitions(now)]
        if not expired:
            return False
        for cover in expired:
            del self._inhibited[cover]
        _LOGGER.info("Inhibition ended for covers %s — back under automatic control", expired)
        await self._async_save_state()
        return True

    def async_setup_listeners(self, on_change: Callable[[], None] = lambda: None) -> Callable[[], None]:
        """Register the state-change listeners of the cover automation.

        When the temperature sensor changes, heat protection is checked
        immediately rather than waiting for the next coordinator poll. When
        closing behind a shut window is on, so is a window sensor change: the
        cover it held up closes the moment the window is shut, and on_change
        is called so the entities reporting the covers left up refresh.
        A cover that missed its scheduled open or close moves as soon as it is
        available again.
        Returns an unsub callable to register with entry.async_on_unload.
        """
        unsubs: list[Callable[[], None]] = []

        temp_sensor = self._config.get(CONF_COVER_TEMP_SENSOR, "")
        if temp_sensor:

            @callback
            def _on_temp_change(_event: Event[EventStateChangedData]) -> None:
                self._entry.async_create_background_task(
                    self._hass, self.async_check_heat_protection(dt_util.now()), "homeshift heat protection"
                )

            _LOGGER.debug("Cover heat protection: listening for changes on '%s'", temp_sensor)
            unsubs.append(async_track_state_change_event(self._hass, [temp_sensor], _on_temp_change))

        window_sensors = sorted(
            {item[CONF_ITEM_WINDOW_SENSOR] for item in self._daily_cover_items() if item.get(CONF_ITEM_WINDOW_SENSOR)}
        )
        if window_sensors and self._close_when_window_shuts():

            async def _close_and_notify() -> None:
                if await self.async_close_behind_shut_windows(dt_util.now()):
                    on_change()

            @callback
            def _on_window_change(event: Event[EventStateChangedData]) -> None:
                new_state = event.data["new_state"]
                if new_state is not None and new_state.state in WINDOW_CLOSED_STATES:
                    self._entry.async_create_background_task(
                        self._hass, _close_and_notify(), "homeshift close behind shut window"
                    )

            _LOGGER.info("Daily cover schedule: closing covers behind shut windows, listening on %s", window_sensors)
            unsubs.append(async_track_state_change_event(self._hass, window_sensors, _on_window_change))

        entities = sorted(
            {*self._daily_cover_targets(), *(item.get(CONF_ITEM_MY_BUTTON) or "" for item in self._daily_cover_items())}
            - {""}
        )
        if entities:

            async def _catch_up_and_notify() -> None:
                await self.async_check_daily_schedule(dt_util.now())
                on_change()

            @callback
            def _on_cover_change(event: Event[EventStateChangedData]) -> None:
                if not (self._missed_opens or self._missed_closes or self._waiting_for_window):
                    return
                if _is_available(event.data["new_state"]) and not _is_available(event.data["old_state"]):
                    self._entry.async_create_background_task(
                        self._hass, _catch_up_and_notify(), "homeshift cover catch-up"
                    )

            unsubs.append(async_track_state_change_event(self._hass, entities, _on_cover_change))

        @callback
        def _unsub_all() -> None:
            for unsub in unsubs:
                unsub()

        return _unsub_all

    @property
    def heat_window_start(self) -> str | None:
        """Start of today's heat protection window (HH:MM), or None.

        The opening time when the covers open today, the sunrise-based time
        otherwise ('skip' only suppresses the opening, not the protection).
        """
        return self.cover_open_time or self._heat_window_fallback

    def heat_window_start_datetime(self, now: datetime) -> datetime | None:
        """Return today's heat window start combined with now's date/tz, or None."""
        start = _parse_time_str(self.heat_window_start) if self.heat_window_start else None
        if start is None:
            return None
        return now.replace(hour=start.hour, minute=start.minute, second=0, microsecond=0)

    def _is_within_daily_window(self, now: datetime) -> bool:
        """Return True when now falls between the heat window start and daily_close_time."""
        if self.heat_window_start is None or self.daily_close_time is None:
            return False
        open_time = _parse_time_str(self.heat_window_start)
        close_time = _parse_time_str(self.daily_close_time)
        if open_time is None or close_time is None:
            return False
        return open_time <= now.time() <= close_time

    async def async_check_heat_protection(self, now: datetime) -> None:
        """Run proactive and reactive heat protection for the configured cover.

        The active window is derived entirely from the Daily Cover Schedule's
        computed times, from the opening time (or, on a 'skip' day, the
        sunrise-based time) to daily_close_time, so heat protection does
        nothing until that feature is configured and has computed today's
        times. Within the window, the cover closes when the temperature
        exceeds the threshold (or, once per day at the window start, when
        today's forecast high does). It never reopens itself once closed —
        it stays closed for the rest of the day; only the next day's normal
        open (or the daily schedule's own unconditional evening close)
        touches it again.
        """
        cover_entities = self._heat_cover_entities()
        temp_sensor = self._config.get(CONF_COVER_TEMP_SENSOR, "")

        if not cover_entities or not temp_sensor:
            return

        if self.heat_window_start is None or self.daily_close_time is None:
            _LOGGER.debug(
                "Cover heat protection: waiting on Daily Cover Schedule's computed "
                "open/close times (not configured yet, or not computed today)"
            )
            return

        # Inhibited covers are left out. Nothing is marked done when that
        # leaves no cover to act on, so heat protection still applies if the
        # inhibition ends later in the day. A My button moves every cover it
        # is paired with, so it is not pressed while any of them is inhibited.
        cover_entities = self._without_inhibited(cover_entities, now)
        if not cover_entities:
            return
        if self._config.get(CONF_COVER_MY_BUTTON) and len(cover_entities) < len(self._heat_cover_entities()):
            _LOGGER.info("Cover heat protection: My button not pressed while one of its covers is inhibited")
            return

        async with self._action_lock:
            await self._async_check_proactive_close(now, cover_entities)
            await self._async_check_reactive_close(now, cover_entities, temp_sensor)

    async def _async_call_service(self, domain: str, service: str, entity_id: str | list[str], context: str) -> bool:
        """Call a cover/button service; log a failure instead of raising it.

        These calls run inside the coordinator update. Letting a
        HomeAssistantError through (a Somfy API timeout, a removed entity)
        failed the whole update and turned every HomeShift entity
        unavailable until the next poll. Returns whether the call succeeded,
        so the caller only records an action as done once it was.
        """
        try:
            await self._hass.services.async_call(domain, service, {"entity_id": entity_id}, blocking=True)
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.warning("%s: %s.%s failed for %s: %s", context, domain, service, entity_id, err)
            return False
        return True

    async def _async_apply_cover_action(self, cover_entities: list[str]) -> bool:
        """Press the configured My button, or call the configured cover service.

        Nothing is sent when every cover already reads closed — typically a
        'skip' day, the covers still down from last night: a My press or a
        stop would only move a closed cover up to its favourite position.
        Returns False when the service call failed.
        """
        states = [self._hass.states.get(entity_id) for entity_id in cover_entities]
        if states and all(state is not None and state.state == "closed" for state in states):
            _LOGGER.debug("Cover heat protection: %s already closed, nothing to send", cover_entities)
            return True

        my_button = self._config.get(CONF_COVER_MY_BUTTON, "")

        if my_button:
            return await self._async_call_service("button", "press", my_button, "Cover heat protection")

        configured_cover_action = self._config.get(CONF_COVER_ACTION, DEFAULT_COVER_ACTION)
        allowed_cover_actions = {"close_cover", "stop_cover"}
        cover_action = configured_cover_action if configured_cover_action in allowed_cover_actions else DEFAULT_COVER_ACTION
        if configured_cover_action not in allowed_cover_actions:
            _LOGGER.warning(
                "Cover heat protection: invalid cover action '%s', falling back to '%s'",
                configured_cover_action,
                DEFAULT_COVER_ACTION,
            )
        return await self._async_call_service("cover", cover_action, cover_entities, "Cover heat protection")

    async def _async_check_proactive_close(self, now: datetime, cover_entities: list[str]) -> None:
        """Close the cover ahead of time when today's forecast high is hot enough.

        Reactive closing (temperature > threshold) only fires once the outdoor
        air is already hot — by then a south-facing room has often already
        absorbed hours of solar/conductive gain that a later closure can't
        undo. Checking the day's forecast once, at cover_open_time, lets the
        cover close before that gain happens (or skip the open->close flicker
        entirely if it's already known to be a hot day).
        Runs at most once per calendar day; a failed forecast lookup or a
        failed close is retried on the next call instead of being marked done,
        within the window only: a forecast that arrives after the evening
        close no longer protects anything. Nor does it close again a cover
        heat protection already closed today, which may have been reopened by
        hand since.
        """
        weather_entity = self._config.get(CONF_COVER_WEATHER_ENTITY, "")
        if not weather_entity:
            return

        today = now.date()
        if self._proactive_checked_date == today or self._heat_closed:
            return

        if not self._is_within_daily_window(now):
            return

        forecast_high = await self._async_get_forecast_high(weather_entity, today)
        if forecast_high is None:
            return

        threshold = float(self._config.get(CONF_COVER_FORECAST_THRESHOLD, DEFAULT_COVER_FORECAST_THRESHOLD))
        if forecast_high <= threshold:
            self._proactive_checked_date = today
            await self._async_save_state()
            return

        _LOGGER.info(
            "Cover proactive close: forecast high=%.1f > threshold=%.1f, closing covers %s",
            forecast_high,
            threshold,
            cover_entities,
        )
        if not await self._async_apply_cover_action(cover_entities):
            return
        self._proactive_checked_date = today
        self._heat_closed = True
        await self._async_save_state()

    async def _async_get_forecast_high(self, weather_entity: str, today: date) -> float | None:
        """Return today's forecast high temperature for weather_entity, or None on failure.

        The daily forecast is picked by its date rather than assumed to be the
        first entry: some providers start the list with tomorrow once the day
        is under way, or keep yesterday's entry until they refresh. Entries
        without a usable date fall back to the first one.
        """
        try:
            # The response is plain JSON, read defensively below.
            response = cast(
                dict[str, Any] | None,
                await self._hass.services.async_call(
                    "weather",
                    "get_forecasts",
                    {"entity_id": weather_entity, "type": "daily"},
                    blocking=True,
                    return_response=True,
                ),
            )
        except Exception as err:  # noqa: BLE001 - defensive boundary around an external service call
            _LOGGER.warning("Cover proactive close: get_forecasts failed for '%s': %s", weather_entity, err)
            return None

        forecasts = [item for item in (response or {}).get(weather_entity, {}).get("forecast") or [] if isinstance(item, dict)]
        if not forecasts:
            return None

        todays = forecasts[0]
        dated = [(item, _forecast_date(item)) for item in forecasts]
        if any(day is not None for _item, day in dated):
            todays = next((item for item, day in dated if day == today), None)
            if todays is None:
                _LOGGER.debug("Cover proactive close: '%s' has no forecast for %s", weather_entity, today)
                return None

        try:
            return float(todays.get("temperature"))
        except (TypeError, ValueError):
            return None

    async def _async_check_reactive_close(self, now: datetime, cover_entities: list[str], temp_sensor: str) -> None:
        """Close the cover when the outdoor temperature exceeds the threshold.

        Only acts within the active window, and only once per day — once
        closed by this automation, it's left alone for the rest of the day
        (see async_check_heat_protection).
        """
        if self._heat_closed:
            return

        if not self._is_within_daily_window(now):
            return

        temp_state = self._hass.states.get(temp_sensor)
        if temp_state is None:
            return

        try:
            temperature = float(temp_state.state)
        except (ValueError, TypeError):
            return

        threshold = float(self._config.get(CONF_COVER_TEMP_THRESHOLD, DEFAULT_COVER_TEMP_THRESHOLD))
        if temperature <= threshold:
            return

        _LOGGER.info(
            "Cover heat protection: temperature=%.1f > threshold=%.1f, closing covers %s",
            temperature,
            threshold,
            cover_entities,
        )
        if not await self._async_apply_cover_action(cover_entities):
            return
        self._heat_closed = True
        await self._async_save_state()

    def is_heat_protection_active(self, now: datetime) -> bool | None:
        """Return whether heat protection conditions are currently met.

        Returns True  when: within the daily open/close window AND temperature > threshold.
        Returns False when: outside the window, or within it but temp <= threshold.
        Returns None  when: not configured, Daily Cover Schedule hasn't computed
                             today's times yet, sensor unavailable, or unparseable values.
        """
        cover_entities = self._heat_cover_entities()
        temp_sensor = self._config.get(CONF_COVER_TEMP_SENSOR, "")

        if not cover_entities or not temp_sensor:
            return None

        if self.heat_window_start is None or self.daily_close_time is None:
            return None

        if not self._is_within_daily_window(now):
            return False

        temp_state = self._hass.states.get(temp_sensor)
        if temp_state is None:
            return None

        try:
            temperature = float(temp_state.state)
        except (ValueError, TypeError):
            return None

        threshold = float(self._config.get(CONF_COVER_TEMP_THRESHOLD, DEFAULT_COVER_TEMP_THRESHOLD))
        return temperature > threshold

    def _get_next_sun_time(self, attr_name: str) -> dt_time | None:
        """Return the local time-of-day for a sun.sun 'next_*' attribute, or None."""
        local_dt = next_sun_datetime(self._hass, attr_name)
        if local_dt is None:
            return None
        return _parse_time_str(local_dt.strftime("%H:%M"))

    # -- daily-schedule targets -------------------------------------------

    def _daily_cover_items(self) -> list[dict]:
        """Return the individually-configured covers, each a {cover, window_sensor} dict.

        Entries without a cover entity are dropped — the window sensor is
        optional, the cover it belongs to is not.
        """
        raw = self._config.get(CONF_DAILY_COVER_ITEMS, []) or []
        return [item for item in raw if isinstance(item, dict) and item.get(CONF_ITEM_COVER)]

    def _daily_cover_targets(self) -> list[str]:
        """Return every cover the daily schedule drives, in configured order."""
        targets: list[str] = []
        for item in self._daily_cover_items():
            cover = item.get(CONF_ITEM_COVER, "")
            if cover and cover not in targets:
                targets.append(cover)
        return targets

    def _covers_behind_an_open_window(self, skip: set[str] | frozenset[str] = frozenset()) -> dict[str, str]:
        """Return {cover: window sensor} for the covers whose window reads open.

        Closing a cover over an open window traps the window (and can damage
        the cover), so the evening close skips these and warns instead. A
        sensor that is missing or unavailable can't establish that the window
        is open, so the cover closes as usual — with a warning, since a
        silently dead sensor would otherwise look like normal operation.
        Keyed by cover, carrying the sensor that blocked it, so the warning
        entity can name both.
        """
        blocked: dict[str, str] = {}
        for item in self._daily_cover_items():
            cover = item.get(CONF_ITEM_COVER, "")
            sensor = item.get(CONF_ITEM_WINDOW_SENSOR, "")
            if not sensor or cover in skip:
                continue

            state = self._hass.states.get(sensor)
            raw_state = str(state.state).strip().lower() if state is not None else ""
            if raw_state in ("", "unknown", "unavailable", "none"):
                _LOGGER.warning(
                    "Daily cover schedule: window sensor '%s' for cover '%s' is unavailable "
                    "(state=%s) — closing the cover anyway",
                    sensor,
                    cover,
                    raw_state or "missing",
                )
                continue

            if raw_state in WINDOW_OPEN_STATES:
                _LOGGER.warning(
                    "Daily cover schedule: not closing cover '%s' — window sensor '%s' reports "
                    "the window open",
                    cover,
                    sensor,
                )
                blocked[cover] = sensor
        return blocked

    def _covers_with_my_button(self) -> set[str]:
        """Return every cover that closes to its My position instead of closing fully.

        These are held back from the bulk close_cover — their button press
        replaces it.
        """
        return {
            item[CONF_ITEM_COVER]
            for item in self._daily_cover_items()
            if item.get(CONF_ITEM_MY_BUTTON)
        }

    def _my_button_presses(
        self, blocked: dict[str, str], skip: set[str] | frozenset[str] = frozenset()
    ) -> list[tuple[str, str]]:
        """Return the (cover, button) presses to send for the My position covers.

        A cover configured with a My position button must not receive
        close_cover — that would run it all the way down, which is exactly
        what the favourite position exists to avoid. Its own button is
        pressed instead. A cover behind an open window is skipped like any
        other.
        """
        presses: list[tuple[str, str]] = []
        for item in self._daily_cover_items():
            cover = item.get(CONF_ITEM_COVER, "")
            button = item.get(CONF_ITEM_MY_BUTTON, "")
            if button and cover not in blocked and cover not in skip:
                presses.append((cover, button))
        return presses

    # -- evening close time ------------------------------------------------

    def _close_elevation(self) -> float:
        """Return the configured close elevation in degrees, or its default."""
        try:
            return float(self._config.get(CONF_DAILY_COVER_CLOSE_ELEVATION, DEFAULT_DAILY_COVER_CLOSE_ELEVATION))
        except (TypeError, ValueError):
            return DEFAULT_DAILY_COVER_CLOSE_ELEVATION

    def _resolve_close_time(self, now: datetime) -> dt_time | None:
        """Return the time the descending sun reaches the configured elevation.

        Falls back to plain sunset when the sun never gets there today, so a
        threshold that has become unreachable cannot leave every cover open
        all night. The config flow refuses an elevation outside the sun's
        yearly range, so this is a safety net for what it cannot check — a
        home whose latitude changed after setup, or an entry restored from
        another location. Records which of the two won in
        daily_close_trigger, so the sensor can report it.
        """
        elevation = self._close_elevation()
        close_time = sun_time_at_elevation(self._hass, elevation, now.date())
        if close_time is not None:
            self.daily_close_trigger = CLOSE_TRIGGER_ELEVATION
            return close_time

        _LOGGER.warning(
            "Daily cover schedule: the sun never reaches %s° on %s — closing at sunset instead",
            elevation,
            now.date(),
        )
        self.daily_close_trigger = CLOSE_TRIGGER_SUNSET
        fallback = sunset_time(self._hass)
        if fallback is None:
            _LOGGER.warning("Daily cover schedule: could not determine sunset time either")
        return fallback

    async def async_compute_daily_schedule(self, now: datetime, day_mode_key: str | None) -> None:
        """Compute today's open/close times for the native daily cover schedule.

        The open time is resolved from CONF_DAILY_COVER_OPEN_TIME_MAP for
        today's day_mode_key: 'sunrise' (the rising sun at
        CONF_DAILY_COVER_OPEN_ELEVATION, floored at CONF_SUNRISE_EARLIEST),
        'skip' (no automatic opening today — sets cover_open_time to None),
        or a fixed 'HH:MM' time. A mode missing from the map falls back to
        DEFAULT_DAILY_COVER_OPEN_TIME.
        Close time comes from _resolve_close_time(): the moment the setting
        sun reaches CONF_DAILY_COVER_CLOSE_ELEVATION degrees above the
        horizon. Unlike opening, closing is not mode-dependent.
        Called when a new calendar day is detected, and again when the day
        mode changes before the morning open has run (the coordinator's
        _async_follow_mode_change): once the covers opened, a later mode
        change no longer moves the open time. Also resets heat protection's closed state, but only when
        the calendar day actually changed: the coordinator's "new day" flag
        lives in memory only, so an HA restart re-runs this for today, and
        clearing the flag then would let heat protection close a cover a
        second time — including one reopened by hand after the morning close.
        """
        today = now.date()
        if self._schedule_computed_date != today:
            self._heat_closed = False
            self._schedule_computed_date = today
            self.covers_left_open = {}
            self.covers_left_open_date = None
            await self._async_save_state()

        if not self._daily_cover_targets():
            return

        open_time_map = parse_key_value_map(self._config.get(CONF_DAILY_COVER_OPEN_TIME_MAP, ""))
        raw_value = open_time_map.get(day_mode_key or "", DEFAULT_DAILY_COVER_OPEN_TIME).strip().lower()

        self.cover_open_time = None
        self.daily_open_trigger = None
        if raw_value == "sunrise":
            target, trigger = self._sunrise_open_time(now.date())
            if target is not None:
                self.cover_open_time = target.strftime("%H:%M")
                self.daily_open_trigger = trigger
            else:
                _LOGGER.warning("Daily cover schedule: could not determine sunrise/earliest open time")
        elif raw_value != "skip":
            open_time = _parse_time_str(raw_value)
            if open_time is not None:
                self.cover_open_time = open_time.strftime("%H:%M")
                self.daily_open_trigger = OPEN_TRIGGER_FIXED
            else:
                _LOGGER.warning(
                    "Daily cover schedule: could not parse open time '%s' for mode '%s'", raw_value, day_mode_key
                )

        close_time = self._resolve_close_time(now)
        self.daily_close_time = close_time.strftime("%H:%M") if close_time is not None else None

        # No opening today: heat protection still starts at the sunrise-based
        # time (or the earliest allowed one when sunrise is unknown).
        fallback = None
        if self.cover_open_time is None:
            fallback = self._sunrise_open_time(now.date())[0] or _parse_time_str(
                self._config.get(CONF_SUNRISE_EARLIEST, DEFAULT_SUNRISE_EARLIEST)
            )
        self._heat_window_fallback = fallback.strftime("%H:%M") if fallback is not None else None

        _LOGGER.info(
            "Daily cover schedule: open_time=%s via %s, close_time=%s via %s (day_mode=%s)",
            self.cover_open_time,
            self.daily_open_trigger,
            self.daily_close_time,
            self.daily_close_trigger,
            day_mode_key,
        )

    def _open_elevation(self) -> float:
        """Return the configured open elevation in degrees, or its default."""
        try:
            return float(self._config.get(CONF_DAILY_COVER_OPEN_ELEVATION, DEFAULT_DAILY_COVER_OPEN_ELEVATION))
        except (TypeError, ValueError):
            return DEFAULT_DAILY_COVER_OPEN_ELEVATION

    def _sunrise_open_time(self, on_date: date) -> tuple[dt_time | None, str | None]:
        """Return the 'sunrise' opening time on `on_date` and what produced it.

        The moment the rising sun reaches CONF_DAILY_COVER_OPEN_ELEVATION,
        floored at CONF_SUNRISE_EARLIEST. When the sun never gets there that
        day, plain sunrise stands in — from the location, else from sun.sun's
        next_rising — so an unreachable threshold cannot keep the covers shut
        all day; like the close, the config flow refuses such a value, so this
        is a safety net. Returns (None, None) when neither is known.
        """
        elevation = self._open_elevation()
        sun = sun_time_at_elevation(self._hass, elevation, on_date, rising=True)
        trigger = OPEN_TRIGGER_ELEVATION
        if sun is None:
            trigger = OPEN_TRIGGER_SUNRISE
            sun = sunrise_time(self._hass, on_date)
            if sun is not None:
                # The location answers, so the threshold really is out of reach.
                _LOGGER.warning(
                    "Daily cover schedule: the sun never reaches %s° on %s — opening at sunrise instead",
                    elevation,
                    on_date,
                )
            else:
                sun = self._get_next_sun_time("next_rising")
        earliest = _parse_time_str(self._config.get(CONF_SUNRISE_EARLIEST, DEFAULT_SUNRISE_EARLIEST))
        if sun is None or earliest is None:
            return None, None
        if earliest > sun:
            return earliest, OPEN_TRIGGER_EARLIEST
        return sun, trigger

    def opened_on(self, day: date) -> bool:
        """Return True once the scheduled morning open has run on `day`.

        Not while every cover missed it: none has moved, so the open time can
        still follow a mode change.
        """
        targets = self._daily_cover_targets()
        return self._daily_opened_date == day and not (targets and self._missed_opens.issuperset(targets))

    def open_datetime(self, now: datetime) -> datetime | None:
        """Return today's computed cover_open_time combined with now's date/tz.

        Lets the coordinator schedule a precise one-shot timer instead of
        relying solely on the periodic poll. Returns None when not
        configured (or today's mode resolved to 'skip').
        """
        open_time = _parse_time_str(self.cover_open_time) if self.cover_open_time else None
        if open_time is None:
            return None
        return now.replace(hour=open_time.hour, minute=open_time.minute, second=0, microsecond=0)

    def close_datetime(self, now: datetime) -> datetime | None:
        """Return today's computed daily_close_time combined with now's date/tz.

        Lets the coordinator schedule a precise one-shot timer instead of
        relying solely on the periodic poll. Returns None when not configured.
        """
        close_time = _parse_time_str(self.daily_close_time) if self.daily_close_time else None
        if close_time is None:
            return None
        return now.replace(hour=close_time.hour, minute=close_time.minute, second=0, microsecond=0)

    async def async_check_daily_schedule(self, now: datetime) -> None:
        """Open covers at today's computed open time, close them at the computed close time.

        Targets the covers of CONF_DAILY_COVER_ITEMS — a list separate from
        CONF_COVER_ENTITIES used by heat protection, so a single unitary cover
        can stay under heat-protection's control while the rest follow the
        daily open/close schedule.
        Each action fires at most once per calendar day. cover_open_time is
        None when today's mode resolved to 'skip' (see
        async_compute_daily_schedule), which naturally skips the open below.
        Closing is unconditional in time — it always happens once per day
        regardless of mode — but skips any cover whose configured window
        sensor reports its window open (see _covers_behind_an_open_window).
        A skipped cover is not retried later that night: the warning is the
        signal to close it by hand.
        Covers configured with a My position button close to that position
        (a button press) instead of receiving close_cover, so a cover that
        must not close fully never does (see _my_button_presses).
        Each cover gets its own call. One that is unavailable or whose call
        fails is tried again, alone, on the next polls and as soon as it is
        available again: until the evening close for a missed open, until the
        next morning for a missed close.
        Inhibited covers (see async_inhibit) receive neither action, and a
        missed action is not caught up once the inhibition ends.
        Both rules apply to the entity ids configured here, which are not
        looked inside: a cover reached through a group entity follows the
        group's command, so list it individually to give it its own
        window sensor or My position.
        """
        targets = self._daily_cover_targets()
        if not targets:
            return

        today = now.date()

        async with self._action_lock:
            await self._async_run_daily_actions(now, today, targets)

    async def _async_run_daily_actions(self, now: datetime, today: date, targets: list[str]) -> None:
        """Send today's open and close actions once each, then catch up the covers they missed.

        Runs under _action_lock: each "already done today" guard below is only
        written after its service call is awaited, so overlapping callers must
        not interleave here.
        """
        open_time = _parse_time_str(self.cover_open_time) if self.cover_open_time else None
        close_time = _parse_time_str(self.daily_close_time) if self.daily_close_time else None
        close_due = close_time is not None and now.time() >= close_time

        if open_time is not None and now.time() >= open_time:
            if close_due:
                # The morning open was missed (Home Assistant down, a cover
                # unavailable all day) and the evening close is due: opening
                # now would only raise the covers to lower them again in the
                # same run.
                if self._daily_opened_date != today:
                    _LOGGER.debug(
                        "Daily cover schedule: open at %s missed and close time %s passed — not caught up",
                        self.cover_open_time,
                        self.daily_close_time,
                    )
            elif self._daily_opened_date != today:
                self._missed_opens = await self._async_open_targets(targets, now)
                self._warn_missed("opened", self._missed_opens, "before the evening close")
                self._daily_opened_date = today
                # Morning: last night's closes are over, whether they waited
                # for the cover to answer or for its window to shut.
                self._missed_closes = set()
                self._waiting_for_window = {}
                await self._async_save_state()
            elif self._missed_opens:
                await self._async_catch_up_opens(targets, now)

        if close_due and self._daily_closed_date != today:
            missed, blocked = await self._async_close_targets(
                targets, f"Daily cover schedule (close_time={self.daily_close_time})", now
            )
            self._warn_missed("closed", missed, "before the next morning open")
            self._missed_opens = set()
            self._missed_closes = missed
            self.covers_left_open = blocked | dict.fromkeys(sorted(missed), "")
            self.covers_left_open_date = today
            self._daily_closed_date = today
            self._waiting_for_window = dict(blocked)
            if blocked and self._close_when_window_shuts():
                for cover, sensor in blocked.items():
                    _LOGGER.info(
                        "Daily cover schedule: cover '%s' will close once window sensor '%s' "
                        "reports the window shut (until the next morning open)",
                        cover,
                        sensor,
                    )
            await self._async_save_state()
        elif self._missed_closes and self._is_night(now):
            await self._async_catch_up_closes(targets, now, today)

        await self._async_close_behind_shut_windows(now)

    @staticmethod
    def _warn_missed(action: str, covers: set[str], limit: str) -> None:
        """Warn once about the covers a scheduled action could not move."""
        if covers:
            _LOGGER.warning(
                "Daily cover schedule: could not be %s: %s — tried again until they answer, %s",
                action,
                sorted(covers),
                limit,
            )

    async def _async_open_targets(self, targets: list[str], now: datetime) -> set[str]:
        """Open the covers, one call each, sent together. Return those that could not be opened.

        Inhibited covers are left alone, and so is a cover heat protection
        closed today: neither counts as missed.
        """
        covers = self._without_inhibited(targets, now)
        if self._heat_closed:
            protected = set(self._heat_cover_entities())
            covers = [cover for cover in covers if cover not in protected]
        # Home Assistant skips an unavailable entity without an error.
        reachable = [cover for cover in covers if self._can_move(cover)]
        if not reachable:
            _LOGGER.debug("Daily cover schedule: no cover to open among %s", targets)
            return set(covers)

        _LOGGER.info("Daily cover schedule: opening covers %s (open_time=%s)", reachable, self.cover_open_time)
        results = await asyncio.gather(
            *(self._async_call_service("cover", "open_cover", [cover], "Daily cover schedule") for cover in reachable)
        )
        return set(covers) - {cover for cover, succeeded in zip(reachable, results, strict=True) if succeeded}

    async def _async_catch_up_opens(self, targets: list[str], now: datetime) -> None:
        """Open the covers this morning's open missed, those that answer now."""
        missed = await self._async_open_targets([cover for cover in targets if cover in self._missed_opens], now)
        if missed != self._missed_opens:
            self._missed_opens = missed
            await self._async_save_state()

    async def _async_catch_up_closes(self, targets: list[str], now: datetime, today: date) -> None:
        """Close the covers last evening's close missed, those that answer now.

        Same rules as the evening close: one whose window is open by now stays
        up and waits for it.
        """
        pending = [cover for cover in targets if cover in self._missed_closes]
        missed, blocked = await self._async_close_targets(pending, "Daily cover schedule, catching up", now)
        if missed == self._missed_closes:
            return
        caught_up = self._missed_closes - missed
        self._missed_closes = missed
        self._waiting_for_window |= blocked
        self.covers_left_open = {
            cover: sensor for cover, sensor in self.covers_left_open.items() if cover not in caught_up
        } | blocked
        if blocked:
            self.covers_left_open_date = today
        await self._async_save_state()

    def _close_when_window_shuts(self) -> bool:
        """Return whether a cover held up by its window closes once the window is shut."""
        return bool(self._config.get(CONF_CLOSE_WHEN_WINDOW_SHUTS, DEFAULT_CLOSE_WHEN_WINDOW_SHUTS))

    @property
    def close_when_window_shuts(self) -> bool:
        """Whether closing behind a shut window is enabled (for diagnostics)."""
        return self._close_when_window_shuts()

    @property
    def waiting_for_window(self) -> dict[str, str]:
        """The covers waiting for their window to shut, as {cover: window sensor}."""
        return dict(self._waiting_for_window)

    @property
    def missed_opens(self) -> list[str]:
        """The covers this morning's open could not move (for diagnostics)."""
        return sorted(self._missed_opens)

    @property
    def missed_closes(self) -> list[str]:
        """The covers last evening's close could not move (for diagnostics)."""
        return sorted(self._missed_closes)

    def _closed_since_last_open(self) -> bool:
        """Return True when the latest scheduled action was the evening close.

        Both can fall on the same date; the close then came after the open.
        """
        if self._daily_closed_date is None:
            return False
        return self._daily_opened_date is None or self._daily_closed_date >= self._daily_opened_date

    def _is_night(self, now: datetime) -> bool:
        """Return True between today's evening close time and today's morning start.

        The morning start is the heat window start: the opening time, or the
        sunrise-based time on a day the covers do not open. Before the new
        day's schedule is computed, just after midnight, the times are still
        yesterday's — and the early hours sit before yesterday's start too.
        """
        current = now.time()
        close_time = _parse_time_str(self.daily_close_time) if self.daily_close_time else None
        start = _parse_time_str(self.heat_window_start) if self.heat_window_start else None
        return (close_time is not None and current >= close_time) or (start is not None and current < start)

    async def async_close_behind_shut_windows(self, now: datetime) -> bool:
        """Close the covers held up last evening whose window has since been shut.

        Returns whether a cover stopped waiting (closed, or found closed).
        """
        async with self._action_lock:
            return await self._async_close_behind_shut_windows(now)

    async def _async_close_behind_shut_windows(self, now: datetime) -> bool:
        """Close the waiting covers whose window now reads shut (under _action_lock).

        Runs from the window sensor listener, and from every poll so that a
        window shut while Home Assistant was down is caught up. Does nothing
        unless CONF_CLOSE_WHEN_WINDOW_SHUTS is on, and only at night: a
        window shut in the daytime never lowers a cover. A window sensor that
        is unavailable establishes nothing, so its cover keeps waiting. An
        inhibited cover keeps waiting too, in case its inhibition ends
        before the morning; one already lowered by hand just stops waiting.
        A cover with a My position button goes to that position, as at the
        evening close.
        """
        if not self._waiting_for_window or not self._close_when_window_shuts() or not self._is_night(now):
            return False

        inhibited = set(self.inhibitions(now))
        buttons = {item[CONF_ITEM_COVER]: item.get(CONF_ITEM_MY_BUTTON, "") for item in self._daily_cover_items()}
        done: list[str] = []
        for cover, sensor in self._waiting_for_window.items():
            if cover not in buttons:
                done.append(cover)  # no longer a managed cover
                continue
            state = self._hass.states.get(sensor)
            if state is None or state.state not in WINDOW_CLOSED_STATES or cover in inhibited:
                continue
            if not self._can_move(cover, buttons[cover]):
                continue  # closed once it is available again
            if self._is_closed(cover):
                done.append(cover)
                continue

            context = f"Daily cover schedule: window '{sensor}' shut"
            if button := buttons[cover]:
                _LOGGER.info("%s — pressing My position button '%s' for cover '%s'", context, button, cover)
                succeeded = await self._async_call_service("button", "press", button, context)
            else:
                _LOGGER.info("%s — closing cover '%s'", context, cover)
                succeeded = await self._async_call_service("cover", "close_cover", [cover], context)
            if succeeded:
                done.append(cover)

        if not done:
            return False
        self._waiting_for_window = {
            cover: sensor for cover, sensor in self._waiting_for_window.items() if cover not in done
        }
        self.covers_left_open = {
            cover: sensor for cover, sensor in self.covers_left_open.items() if cover not in done
        }
        await self._async_save_state()
        return True

    async def _async_close_targets(
        self, targets: list[str], context: str, now: datetime
    ) -> tuple[set[str], dict[str, str]]:
        """Close `targets`, daily-schedule covers, the way the evening close does.

        A cover whose window sensor reports the window open is left up (and
        warned about); a cover with a My position button gets a press of
        that button instead of close_cover; everything else gets
        close_cover. A cover that already reads closed — lowered by hand
        before the close time — receives nothing: a My press would raise it
        back to its favourite position, and some integrations reject a close
        on a closed cover. Inhibited covers are left alone and are not
        reported as left up. Each cover gets its own call, so one failing
        cover never holds back the others. Returns the covers that could not
        be closed (unavailable, or a failed call), and those left up as
        {cover: window sensor}.
        """
        inhibited = set(self.inhibitions(now))
        skip = inhibited | (set(self._daily_cover_targets()) - set(targets))
        blocked = self._covers_behind_an_open_window(skip)
        already_closed = {entity_id for entity_id in targets if self._is_closed(entity_id)}
        presses = [
            (cover, button) for cover, button in self._my_button_presses(blocked, skip) if cover not in already_closed
        ]
        # Covers with an open window, with their own My button, already
        # down, or inhibited are handled separately — everything else gets
        # close_cover.
        handled = set(blocked) | self._covers_with_my_button() | already_closed | inhibited
        close_targets = [entity_id for entity_id in targets if entity_id not in handled]

        if already_closed:
            _LOGGER.debug("%s: already closed, nothing to send: %s", context, sorted(already_closed))

        # Home Assistant skips an unavailable entity without an error.
        missed = {cover for cover in close_targets if not self._can_move(cover)}
        missed |= {cover for cover, button in presses if not self._can_move(cover, button)}
        for cover in close_targets:
            if cover in missed:
                continue
            _LOGGER.info("%s: closing cover '%s'", context, cover)
            if not await self._async_call_service("cover", "close_cover", [cover], context):
                missed.add(cover)

        for cover, button in presses:
            if cover in missed:
                continue
            _LOGGER.info("%s: pressing My position button '%s' for cover '%s'", context, button, cover)
            if not await self._async_call_service("button", "press", button, context):
                missed.add(cover)

        if not close_targets and not presses and blocked:
            _LOGGER.warning("%s: nothing closed — every cover left to close is behind an open window", context)

        return missed, blocked

    def _can_move(self, cover: str, button: str = "") -> bool:
        """Return whether a cover, and the My button that closes it if any, can receive a command."""
        return all(_is_available(self._hass.states.get(entity_id)) for entity_id in (cover, button) if entity_id)

    def _is_closed(self, entity_id: str) -> bool:
        """Return whether the cover's state reads closed."""
        state = self._hass.states.get(entity_id)
        return state is not None and state.state == "closed"

    # -- manual actions ----------------------------------------------------

    async def async_open_covers_now(self) -> bool:
        """Open every daily-schedule cover now, whatever the time or the mode.

        Same command as the scheduled morning open, sent on demand (the
        Open covers button, the homeshift.open_covers service). It runs even
        on a 'skip' day, and does not touch the "already opened today"
        state: the scheduled open still runs at its time (an open command on
        open covers changes nothing). Returns whether the call succeeded;
        a failure is logged, never raised. Inhibited covers are left out: an
        inhibition is precisely a request to leave them where they are.
        """
        targets = self._daily_cover_targets()
        if not targets:
            _LOGGER.warning("Manual cover open: no cover configured in the daily schedule")
            return False
        targets = self._without_inhibited(targets, dt_util.now())
        if not targets:
            _LOGGER.info("Manual cover open: every configured cover is inhibited")
            return True
        async with self._action_lock:
            # Asked to be open: an evening close missed earlier is off.
            if self._missed_closes:
                self._missed_closes = set()
                await self._async_save_state()
            _LOGGER.info("Manual cover open: opening covers %s", targets)
            return await self._async_call_service("cover", "open_cover", targets, "Manual cover open")

    async def async_close_covers_now(self) -> bool:
        """Close every daily-schedule cover now, the way the evening close does.

        Same rules as the scheduled close: a cover behind an open window is
        left up (and warned about in the log), a cover with a My position
        button gets a press of that button. It does not touch the "already
        closed today" state nor the covers-left-open warning, which belong
        to the scheduled close: that close still runs at its time. Inhibited
        covers are left out, as in the scheduled close. Returns
        whether every call succeeded; a failure is logged, never raised.
        """
        targets = self._daily_cover_targets()
        if not targets:
            _LOGGER.warning("Manual cover close: no cover configured in the daily schedule")
            return False
        async with self._action_lock:
            # Asked to be closed: a morning open missed earlier is off.
            if self._missed_opens:
                self._missed_opens = set()
                await self._async_save_state()
            missed, _blocked = await self._async_close_targets(targets, "Manual cover close", dt_util.now())
            return not missed
