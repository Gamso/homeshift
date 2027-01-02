"""Shared fixtures and helpers for HomeShift coordinator tests."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.homeshift.const import (
    CONF_CALENDAR_ENTITY,
    CONF_DAY_MODE_MAP,
    CONF_EVENT_MODE_MAP,
    CONF_HOLIDAY_CALENDAR,
    CONF_MODE_ABSENCE,
    CONF_MODE_DEFAULT,
    CONF_MODE_HOLIDAY,
    CONF_MODE_WEEKEND,
    CONF_OVERRIDE_DURATION,
    CONF_EARLY_SWITCH_MINUTES,
    CONF_SCHEDULERS_PER_MODE,
    CONF_CHAUFFAGE_SCHEDULES,
    CONF_THERMOSTAT_MODE_MAP,
    DEFAULT_OVERRIDE_DURATION,
    DEFAULT_EARLY_SWITCH_MINUTES,
    EVENT_NONE,
    LOCALIZED_DEFAULTS,
)

# Use French locale defaults for all tests
_FR = LOCALIZED_DEFAULTS["fr"]

# Parse the FR day mode map: "home:Maison, work:Travail, remote:Télétravail, away:Absence"
_fr_day_map: dict[str, str] = {k.strip(): v.strip() for k, _, v in (p.partition(":") for p in _FR[CONF_DAY_MODE_MAP].split(","))}
# Parse the FR event map: "Vacances:home, Télétravail:remote"  → {lowercase_kw: key}
_fr_event_map_raw: dict[str, str] = {k.strip().lower(): v.strip() for k, _, v in (p.partition(":") for p in _FR[CONF_EVENT_MODE_MAP].split(","))}

# today_type values returned by the coordinator (lowercase event keywords from the FR map)
EVENT_REMOTE: str = next(k for k, v in _fr_event_map_raw.items() if v == "remote")  # "télétravail"
EVENT_VACATION: str = next(k for k, v in _fr_event_map_raw.items() if v == "home")  # "vacances"
# EVENT_NONE is the sentinel "None" from const
EVENT_NONE = EVENT_NONE  # re-export

# Display values (used for coordinator.day_mode assertions)
DEFAULT_DAY_MODES: list[str] = list(_fr_day_map.values())
DEFAULT_THERMOSTAT_MODE_MAP: str = _FR[CONF_THERMOSTAT_MODE_MAP]
DEFAULT_MODE_DEFAULT: str = _fr_day_map[_FR[CONF_MODE_DEFAULT]]  # key "work" → "Travail"
DEFAULT_MODE_WEEKEND: str = _fr_day_map[_FR[CONF_MODE_WEEKEND]]  # key "home"  → "Maison"
DEFAULT_MODE_HOLIDAY: str = _fr_day_map[_FR[CONF_MODE_HOLIDAY]]  # key "home"  → "Maison"
DEFAULT_MODE_ABSENCE: str = _fr_day_map[_FR[CONF_MODE_ABSENCE]]  # key "away" → "Absence"
DEFAULT_EVENT_MODE_MAP: str = _FR[CONF_EVENT_MODE_MAP]

def set_day_mode(coordinator, display: str) -> None:
    """Put a coordinator in a day mode for a test, without any side effect.

    Unlike async_set_day_mode() it starts no override, refreshes no
    scheduler and saves nothing. Like a manual choice, it marks absence as
    picked by hand.
    """
    coordinator._day_mode = display
    coordinator._absence_is_manual = display == coordinator._mode_absence


def make_mock_hass() -> MagicMock:
    """Return a MagicMock hass with language='fr' for get_localized_defaults."""
    hass = MagicMock()
    hass.config.language = "fr"
    return hass


def states_get(states: dict):
    """Return a states.get serving `states`, with every cover and button not listed there available."""

    def _get(entity_id: str):
        if entity_id not in states and entity_id.startswith(("cover.", "button.")):
            return MagicMock(state="unknown", attributes={})
        return states.get(entity_id)

    return _get


def make_mock_entry(
    calendar_entity: str = "calendar.teletravail",
    holiday_calendar: str = "calendar.jours_feries",
    override_duration: int = DEFAULT_OVERRIDE_DURATION,
    early_switch_minutes: int = DEFAULT_EARLY_SWITCH_MINUTES,
    schedulers_per_mode: dict | None = None,
    mode_default: str | None = None,
    mode_weekend: str | None = None,
    mode_holiday: str | None = None,
    event_mode_map: str | None = None,
    mode_absence: str | None = None,
    thermostat_mode_map: str | None = None,
    chauffage_schedules: dict | None = None,
) -> MagicMock:
    """Create a mock ConfigEntry."""
    entry = MagicMock()
    entry.entry_id = "test_entry"
    entry.data = {
        CONF_CALENDAR_ENTITY: calendar_entity,
        CONF_HOLIDAY_CALENDAR: holiday_calendar,
        CONF_DAY_MODE_MAP: _FR[CONF_DAY_MODE_MAP],
        CONF_THERMOSTAT_MODE_MAP: thermostat_mode_map or DEFAULT_THERMOSTAT_MODE_MAP,
        CONF_OVERRIDE_DURATION: override_duration,
        CONF_EARLY_SWITCH_MINUTES: early_switch_minutes,
        CONF_SCHEDULERS_PER_MODE: schedulers_per_mode or {},
        CONF_CHAUFFAGE_SCHEDULES: chauffage_schedules or {},
        CONF_MODE_DEFAULT: mode_default if mode_default is not None else _FR[CONF_MODE_DEFAULT],
        CONF_MODE_WEEKEND: mode_weekend if mode_weekend is not None else _FR[CONF_MODE_WEEKEND],
        CONF_MODE_HOLIDAY: mode_holiday if mode_holiday is not None else _FR[CONF_MODE_HOLIDAY],
        CONF_EVENT_MODE_MAP: event_mode_map if event_mode_map is not None else DEFAULT_EVENT_MODE_MAP,
        CONF_MODE_ABSENCE: mode_absence if mode_absence is not None else _FR[CONF_MODE_ABSENCE],
    }
    return entry


def make_calendar_state(
    state: str = "on",
    message: str = "",
    start_time: str = "",
    end_time: str = "",
) -> MagicMock:
    """Create a mock calendar entity state."""
    mock_state = MagicMock()
    mock_state.state = state
    mock_state.attributes = {
        "message": message,
        "start_time": start_time,
        "end_time": end_time,
    }
    return mock_state


@pytest.fixture(autouse=True)
def _no_card_registration():
    """The bundled card needs a real http/frontend; test_frontend.py covers it."""
    with patch("custom_components.homeshift.async_register_card", new=AsyncMock()):
        yield
