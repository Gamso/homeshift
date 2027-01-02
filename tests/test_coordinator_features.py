"""Tests for HomeShiftCoordinator: ICS events, manual override, thermostat mode keys, scheduler refresh."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone, UTC
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.homeshift.coordinator import HomeShiftCoordinator, MIDDAY_HOUR

from .conftest import (
    set_day_mode,
    make_mock_hass,
    make_mock_entry,
    make_calendar_state,
    states_get,
)

try:
    from icalendar import Calendar
    HAS_ICALENDAR = True
except ImportError:
    Calendar = None  # type: ignore[assignment,misc]
    HAS_ICALENDAR = False

TELETRAVAIL_ICS = Path(__file__).parent.parent / "calendars" / "teletravail.ics"

def _cover_items(*entity_ids: str) -> list[dict]:
    """Build daily-cover items for plain covers (no window sensor, no My button)."""
    return [
        {"cover": entity_id, "window_sensor": "", "my_button": ""} for entity_id in entity_ids
    ]



# ---------------------------------------------------------------------------
# ICS half-day integration tests
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not HAS_ICALENDAR, reason="icalendar not installed")
class TestIcsHalfDayEvents:
    """Verify the teletravail ICS calendar contains the expected timed half-day events."""

    def test_has_timed_remote_events(self):
        """Has timed remote events."""
        with open(TELETRAVAIL_ICS, "rb") as f:
            cal = Calendar.from_ical(f.read())
            events = [c for c in cal.walk() if c.name == "VEVENT"]
            timed = [
                ev for ev in events
                if "Télétravail" in str(ev.get("SUMMARY", ""))
                and hasattr(ev.get("DTSTART").dt, "hour")
            ]
            assert len(timed) >= 2

    def test_has_afternoon_event(self):
        """Has afternoon event."""
        with open(TELETRAVAIL_ICS, "rb") as f:
            cal = Calendar.from_ical(f.read())
            events = [c for c in cal.walk() if c.name == "VEVENT"]
            afternoon = [
                ev for ev in events
                if "Télétravail" in str(ev.get("SUMMARY", ""))
                and hasattr(ev.get("DTSTART").dt, "hour")
                and ev.get("DTSTART").dt.hour >= MIDDAY_HOUR
            ]
            assert len(afternoon) >= 1

    def test_has_morning_event(self):
        """Has morning event."""
        with open(TELETRAVAIL_ICS, "rb") as f:
            cal = Calendar.from_ical(f.read())
            events = [c for c in cal.walk() if c.name == "VEVENT"]
            morning = [
                ev for ev in events
                if "Télétravail" in str(ev.get("SUMMARY", ""))
                and hasattr(ev.get("DTSTART").dt, "hour")
                and ev.get("DTSTART").dt.hour < MIDDAY_HOUR
            ]
            assert len(morning) >= 1


class TestIcsHalfDayEventsBasic:
    """Basic text-level checks on the teletravail ICS file content."""

    def test_ics_contains_timed_events(self):
        """Ics contains timed events."""
        content = TELETRAVAIL_ICS.read_text()
        assert "DTSTART;TZID=" in content

    def test_ics_contains_afternoon_description(self):
        """Ics contains afternoon description."""
        content = TELETRAVAIL_ICS.read_text()
        assert "après-midi" in content.lower()

    def test_ics_contains_morning_description(self):
        """Ics contains morning description."""
        content = TELETRAVAIL_ICS.read_text()
        assert "matin" in content.lower()

    def test_ics_timed_event_count(self):
        """Ics timed event count."""
        content = TELETRAVAIL_ICS.read_text()
        count = content.count("DTSTART;TZID=")
        assert count >= 3


# ---------------------------------------------------------------------------
# Manual override duration
# ---------------------------------------------------------------------------

class TestPredictionAfterAManualChange:
    """A manual mode change recomputes the prediction at once, not at the next poll."""

    async def test_the_prediction_follows_the_mode_picked_by_hand(self):
        hass = make_mock_hass()
        hass.states.get.return_value = make_calendar_state(state="off")
        hass.services.async_call = AsyncMock(return_value={"calendar.teletravail": {"events": []}})
        entry = make_mock_entry()
        coordinator = HomeShiftCoordinator(hass, entry)
        now = datetime(2026, 3, 11, 9, 0, 0)  # Wednesday, a work day

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = now
            await coordinator.async_update_data()
            assert coordinator.day_mode == "Travail"
            assert coordinator.next_mode_predicted == "Maison"  # Saturday

            await coordinator.async_set_day_mode("Télétravail")

        # Back to work at the next midnight, no longer only on Saturday.
        assert coordinator.next_mode_predicted == "Travail"
        assert coordinator.next_mode_at == datetime(2026, 3, 12, 0, 0, 0)

class TestPredictionDuringAManualOverride:
    """Nothing is announced before the manual override ends."""

    WEDNESDAY = datetime(2026, 3, 11, 20, 0, 0)

    def _coordinator(self, events=None, **entry):
        hass = make_mock_hass()
        hass.states.get.return_value = make_calendar_state(state="off")
        hass.services.async_call = AsyncMock(return_value={"calendar.teletravail": {"events": events or []}})
        coordinator = HomeShiftCoordinator(hass, make_mock_entry(**entry))
        set_day_mode(coordinator, "Travail")
        return coordinator

    async def _pick(self, coordinator, mode: str):
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = self.WEDNESDAY
            await coordinator.async_set_day_mode(mode)

    async def test_the_change_is_announced_at_the_end_of_the_override(self):
        coordinator = self._coordinator(override_duration=16 * 60)

        await self._pick(coordinator, "Télétravail")

        assert coordinator.next_mode_predicted == "Travail"
        assert coordinator.next_mode_at == datetime(2026, 3, 12, 12, 0, 0)  # noon, not midnight

    async def test_the_mode_announced_is_the_one_of_that_moment(self):
        """A remote afternoon is running when the override ends."""
        event = {"summary": "Télétravail", "start": "2026-03-12T10:00:00", "end": "2026-03-12T18:00:00"}
        coordinator = self._coordinator([event], override_duration=16 * 60)

        await self._pick(coordinator, "Maison")

        assert coordinator.next_mode_predicted == "Télétravail"
        assert coordinator.next_mode_at == datetime(2026, 3, 12, 12, 0, 0)

    async def test_an_override_ending_in_the_same_mode_announces_the_next_change(self):
        coordinator = self._coordinator(override_duration=16 * 60)

        await self._pick(coordinator, "Travail")

        assert coordinator.next_mode_predicted == "Maison"
        assert coordinator.next_mode_at == datetime(2026, 3, 14, 0, 0, 0)  # Saturday

    async def test_the_same_mode_picked_again_moves_the_change(self):
        coordinator = self._coordinator(override_duration=60)
        await self._pick(coordinator, "Télétravail")
        assert coordinator.next_mode_at == datetime(2026, 3, 11, 21, 0, 0)

        coordinator.set_override_duration_minutes(120)
        await self._pick(coordinator, "Télétravail")

        assert coordinator.next_mode_at == datetime(2026, 3, 11, 22, 0, 0)

    async def test_an_absence_picked_by_hand_announces_no_change(self):
        coordinator = self._coordinator()

        await self._pick(coordinator, "Absence")

        assert coordinator.day_mode == "Absence"
        assert coordinator.next_mode_predicted == "Absence"
        assert coordinator.next_mode_at is None


class TestManualOverrideDuration:
    """Verify that a manual override duration blocks automatic calendar-driven changes."""

    async def test_override_blocks_auto_update(self):
        """After a manual change with override_duration=120, auto-update is blocked."""
        hass = make_mock_hass()
        entry = make_mock_entry(override_duration=120)
        coordinator = HomeShiftCoordinator(hass, entry)

        base_time = datetime(2026, 3, 12, 9, 0, 0)

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = base_time
            await coordinator.async_set_day_mode("Télétravail")

        assert coordinator.override_until is not None

        hass.states.get.return_value = make_calendar_state(
            state="on",
            message="Vacances",
            start_time="2026-03-12 00:00:00",
            end_time="2026-03-13 00:00:00",
        )
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 3, 12, 10, 0, 0)
            await coordinator.async_update_data()

        assert coordinator.day_mode == "Télétravail"

    async def test_override_expiry_resumes_auto_update(self):
        """After the override expires, automatic mode changes resume."""
        hass = make_mock_hass()
        entry = make_mock_entry(override_duration=60)
        coordinator = HomeShiftCoordinator(hass, entry)

        base_time = datetime(2026, 3, 12, 9, 0, 0)

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = base_time
            await coordinator.async_set_day_mode("Télétravail")

        hass.states.get.return_value = make_calendar_state(
            state="on",
            message="Vacances",
            start_time="2026-03-12 00:00:00",
            end_time="2026-03-13 00:00:00",
        )
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 3, 12, 10, 1, 0)
            await coordinator.async_update_data()

        assert coordinator.override_until is None
        assert coordinator.day_mode == "Maison"

    async def test_override_zero_does_not_block(self):
        """When override_duration is 0 (disabled), auto-update works immediately."""
        hass = make_mock_hass()
        entry = make_mock_entry(override_duration=0)
        coordinator = HomeShiftCoordinator(hass, entry)


        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 3, 12, 9, 0, 0)
            await coordinator.async_set_day_mode("Télétravail")

        assert coordinator.override_until is None

        hass.states.get.return_value = make_calendar_state(
            state="on",
            message="Vacances",
            start_time="2026-03-12 00:00:00",
            end_time="2026-03-13 00:00:00",
        )
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 3, 12, 9, 5, 0)
            await coordinator.async_update_data()

        assert coordinator.day_mode == "Maison"

    async def test_new_manual_change_resets_override_timer(self):
        """A second manual change resets (extends) the override deadline."""
        hass = make_mock_hass()
        entry = make_mock_entry(override_duration=60)
        coordinator = HomeShiftCoordinator(hass, entry)

        first_time = datetime(2026, 3, 12, 9, 0, 0)
        second_time = datetime(2026, 3, 12, 9, 30, 0)

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = first_time
            await coordinator.async_set_day_mode("Télétravail")

        first_override = coordinator.override_until
        assert first_override is not None

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = second_time
            await coordinator.async_set_day_mode("Travail")

        second_override = coordinator.override_until
        assert second_override is not None
        assert second_override > first_override

    async def test_override_until_appears_in_coordinator_data(self):
        """override_until is exposed in coordinator.data after a manual change."""
        hass = make_mock_hass()
        hass.states.get.return_value = make_calendar_state(state="off")
        entry = make_mock_entry(override_duration=60)
        coordinator = HomeShiftCoordinator(hass, entry)

        result = await coordinator.async_update_data()
        assert result.get("override_until") is None

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 3, 12, 9, 0, 0)
            await coordinator.async_set_day_mode("Télétravail")

        assert coordinator.data.get("override_until") is not None
        assert "2026-03-12" in coordinator.data["override_until"]

    def test_set_override_duration_via_setter_updates_runtime_value(self):
        """set_override_duration_minutes() changes the runtime override duration."""
        hass = make_mock_hass()
        entry = make_mock_entry(override_duration=0)
        coordinator = HomeShiftCoordinator(hass, entry)

        assert coordinator.override_duration_minutes == 0
        coordinator.set_override_duration_minutes(90)
        assert coordinator.override_duration_minutes == 90

    async def test_runtime_override_duration_takes_effect_on_next_manual_change(self):
        """After set_override_duration_minutes(90), the next manual change uses 90 min."""
        hass = make_mock_hass()
        entry = make_mock_entry(override_duration=0)
        coordinator = HomeShiftCoordinator(hass, entry)

        coordinator.set_override_duration_minutes(90)

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 3, 12, 9, 0, 0)
            await coordinator.async_set_day_mode("Télétravail")

        assert coordinator.override_until is not None
        assert coordinator.override_until.minute == 30
        assert coordinator.override_until.hour == 10

    def test_set_override_duration_zero_clamps_correctly(self):
        """set_override_duration_minutes(0) is valid and disables the override."""
        hass = make_mock_hass()
        entry = make_mock_entry(override_duration=120)
        coordinator = HomeShiftCoordinator(hass, entry)

        coordinator.set_override_duration_minutes(0)
        assert coordinator.override_duration_minutes == 0

    def test_set_override_duration_negative_clamps_to_zero(self):
        """Negative values are clamped to 0."""
        hass = make_mock_hass()
        entry = make_mock_entry()
        coordinator = HomeShiftCoordinator(hass, entry)
        coordinator.set_override_duration_minutes(-5)
        assert coordinator.override_duration_minutes == 0


# ---------------------------------------------------------------------------
# Thermostat mode key resolution
# ---------------------------------------------------------------------------

class TestThermostatModeKeyResolution:
    """Verify thermostat_mode accepts display values AND internal keys."""

    async def test_set_thermostat_mode_by_display_value(self):
        """Set thermostat mode by display value."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        await coordinator.async_set_thermostat_mode("Chauffage")
        assert coordinator.thermostat_mode == "Chauffage"
        assert coordinator.thermostat_mode_key == "heating"

    async def test_set_thermostat_mode_by_internal_key_exact_case(self):
        """Set thermostat mode by internal key exact case."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        await coordinator.async_set_thermostat_mode("heating")
        assert coordinator.thermostat_mode == "Chauffage"
        assert coordinator.thermostat_mode_key == "heating"

    async def test_set_thermostat_mode_by_internal_key_lowercase(self):
        """Set thermostat mode by internal key lowercase."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        await coordinator.async_set_thermostat_mode("heating")
        assert coordinator.thermostat_mode == "Chauffage"

    async def test_set_thermostat_mode_off_key(self):
        """Set thermostat mode off key."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        await coordinator.async_set_thermostat_mode("off")
        assert coordinator.thermostat_mode == "Eteint"
        assert coordinator.thermostat_mode_key == "off"

    async def test_set_thermostat_mode_unknown_rejected(self):
        """Set thermostat mode unknown rejected."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        initial = coordinator.thermostat_mode
        await coordinator.async_set_thermostat_mode("unknown_mode")
        assert coordinator.thermostat_mode == initial

    async def test_thermostat_mode_key_in_coordinator_data(self):
        """Thermostat mode key in coordinator data."""
        hass = make_mock_hass()
        hass.states.get.return_value = make_calendar_state(state="off")
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        result = await coordinator.async_update_data()
        assert "thermostat_mode_key" in result
        assert result["thermostat_mode_key"] in ("off", "heating", "cooling", "ventilation")


# ---------------------------------------------------------------------------
# Scheduler refresh
# ---------------------------------------------------------------------------

class TestSchedulerRefresh:
    """Verify async_refresh_schedulers turns on/off the right switches."""

    def _hass(self):
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.return_value = make_calendar_state(state="off")
        return hass

    async def test_active_schedulers_turned_on_others_off(self):
        """Active schedulers turned on others off."""
        schedulers = {
            "home": ["switch.sched_maison"],
            "work": ["switch.sched_travail_a", "switch.sched_travail_b"],
            "remote": ["switch.sched_teletravail"],
        }
        hass = self._hass()
        coordinator = HomeShiftCoordinator(
            hass, make_mock_entry(schedulers_per_mode=schedulers)
        )
        set_day_mode(coordinator, "Travail")

        await coordinator.async_refresh_schedulers()

        calls = hass.services.async_call.call_args_list
        on_calls  = [c for c in calls if c.args[1] == "turn_on"]
        off_calls = [c for c in calls if c.args[1] == "turn_off"]

        assert len(on_calls) == 1
        assert set(on_calls[0].args[2]["entity_id"]) == {
            "switch.sched_travail_a",
            "switch.sched_travail_b",
        }
        assert len(off_calls) == 1
        assert set(off_calls[0].args[2]["entity_id"]) == {
            "switch.sched_maison",
            "switch.sched_teletravail",
        }

    async def test_no_schedulers_configured_does_nothing(self):
        """No schedulers configured does nothing."""
        hass = self._hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry(schedulers_per_mode={}))
        await coordinator.async_refresh_schedulers()
        hass.services.async_call.assert_not_called()

    async def test_active_mode_with_no_switches_only_turns_off_others(self):
        """Active mode with no switches only turns off others."""
        schedulers = {
            "home": ["switch.sched_maison"],
            "work": [],
            "remote": ["switch.sched_teletravail"],
        }
        hass = self._hass()
        coordinator = HomeShiftCoordinator(
            hass, make_mock_entry(schedulers_per_mode=schedulers)
        )
        set_day_mode(coordinator, "Travail")

        await coordinator.async_refresh_schedulers()

        calls = hass.services.async_call.call_args_list
        on_calls  = [c for c in calls if c.args[1] == "turn_on"]
        off_calls = [c for c in calls if c.args[1] == "turn_off"]

        assert len(on_calls) == 0
        assert len(off_calls) == 1
        assert set(off_calls[0].args[2]["entity_id"]) == {
            "switch.sched_maison",
            "switch.sched_teletravail",
        }

    async def test_shared_switch_not_turned_off(self):
        """Shared switch not turned off."""
        shared = "switch.shared"
        schedulers = {
            "home": [shared, "switch.maison_only"],
            "work": [shared],
        }
        hass = self._hass()
        coordinator = HomeShiftCoordinator(
            hass, make_mock_entry(schedulers_per_mode=schedulers)
        )
        set_day_mode(coordinator, "Travail")

        await coordinator.async_refresh_schedulers()

        calls = hass.services.async_call.call_args_list
        off_calls = [c for c in calls if c.args[1] == "turn_off"]
        turned_off = set(off_calls[0].args[2]["entity_id"]) if off_calls else set()
        assert shared not in turned_off
        assert "switch.maison_only" in turned_off

    async def test_mode_change_triggers_scheduler_refresh(self):
        """Mode change triggers scheduler refresh."""
        schedulers = {
            "home": ["switch.sched_maison"],
            "remote": ["switch.sched_teletravail"],
        }
        hass = self._hass()
        coordinator = HomeShiftCoordinator(
            hass, make_mock_entry(schedulers_per_mode=schedulers)
        )

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 3, 12, 9, 0, 0)
            await coordinator.async_set_day_mode("Télétravail")

        on_calls = [
            c for c in hass.services.async_call.call_args_list
            if c.args[1] == "turn_on"
        ]
        assert any(
            "switch.sched_teletravail" in c.args[2]["entity_id"]
            for c in on_calls
        )

    async def test_a_scheduler_schedule_driving_a_climate_is_left_alone(self):
        """ha-chauffage schedules the climates: a Scheduler schedule setting one is not switched."""
        heating = MagicMock()
        heating.attributes = {"actions": [{"service": "climate.set_temperature", "data": {"temperature": 19}}]}
        vanes = MagicMock()
        vanes.attributes = {"actions": [{"service": "climate.set_swing_horizontal_mode"}]}
        hass = self._hass()
        hass.states.get.side_effect = {"switch.heating": heating, "switch.vanes": vanes}.get
        coordinator = HomeShiftCoordinator(
            hass, make_mock_entry(schedulers_per_mode={"work": ["switch.heating", "switch.vanes"], "home": []})
        )
        set_day_mode(coordinator, "Travail")

        with patch("custom_components.homeshift.coordinator.ir") as ir_mock:
            await coordinator.async_refresh_schedulers()

        switched = [entity for c in hass.services.async_call.call_args_list for entity in c.args[2]["entity_id"]]
        assert switched == ["switch.vanes"]
        ir_mock.async_create_issue.assert_called_once()
        assert ir_mock.async_create_issue.call_args.kwargs["translation_placeholders"] == {"schedules": "switch.heating"}

class TestOverlappingModeChanges:
    """Two mode changes in a row must leave the switches of the last one only."""

    async def test_a_mode_corrected_at_once_leaves_no_switch_of_the_first(self):
        states = {switch: "off" for switch in ("switch.h", "switch.w", "switch.r")}
        gate = asyncio.Event()
        first_call = asyncio.Event()

        async def _call(domain, service, data=None, **_kwargs):
            if domain != "switch":
                return None
            if not first_call.is_set():
                first_call.set()
                await gate.wait()  # the first switch answers slowly
            await asyncio.sleep(0)
            for entity_id in data["entity_id"]:
                states[entity_id] = "on" if service == "turn_on" else "off"
            return None

        hass = make_mock_hass()
        hass.states.get.side_effect = lambda entity_id: MagicMock(
            state=states.get(entity_id, "off"), attributes={}
        )
        hass.services.async_call = AsyncMock(side_effect=_call)
        coordinator = HomeShiftCoordinator(
            hass,
            make_mock_entry(
                schedulers_per_mode={"home": ["switch.h"], "work": ["switch.w"], "remote": ["switch.r"]}
            ),
        )

        first = asyncio.create_task(coordinator.async_set_day_mode("home"))
        await first_call.wait()
        second = asyncio.create_task(coordinator.async_set_day_mode("remote"))
        for _ in range(20):
            await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(first, second)

        assert coordinator.day_mode_key == "remote"
        assert states == {"switch.h": "off", "switch.w": "off", "switch.r": "on"}

class TestUnreachableModeSwitches:
    """A switch that could not be set at the mode change is set once it answers."""

    WEDNESDAY = datetime(2026, 3, 11, 10, 0, 0)

    def _setup(self, states: dict[str, str], fail: bool = False):
        from homeassistant.exceptions import HomeAssistantError

        sent: list[tuple[str, list[str]]] = []
        failing = [fail]

        async def _call(domain, service, data=None, **_kwargs):
            if domain != "switch":
                return None
            sent.append((service, data["entity_id"]))
            if failing[0]:
                raise HomeAssistantError("timeout")
            for entity_id in data["entity_id"]:
                states[entity_id] = "on" if service == "turn_on" else "off"
            return None

        hass = make_mock_hass()
        hass.states.get.side_effect = lambda entity_id: (
            MagicMock(state=states[entity_id], attributes={}) if entity_id in states else None
        )
        hass.services.async_call = AsyncMock(side_effect=_call)
        coordinator = HomeShiftCoordinator(
            hass, make_mock_entry(schedulers_per_mode={"home": ["switch.h"], "work": ["switch.w"]})
        )
        coordinator._store = MagicMock(async_save=AsyncMock())
        set_day_mode(coordinator, "Travail")
        return coordinator, sent, failing

    async def _poll(self, coordinator):
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = self.WEDNESDAY
            await coordinator.async_update_data()

    @pytest.fixture
    def states(self):
        return {
            "calendar.teletravail": "off",
            "calendar.jours_feries": "off",
            "switch.h": "on",
            "switch.w": "unavailable",
        }

    async def test_an_unavailable_switch_is_set_when_it_comes_back(self, states, caplog):
        coordinator, sent, _failing = self._setup(states)
        await coordinator.async_refresh_schedulers()
        assert sent == [("turn_off", ["switch.h"])]
        assert "switch.w" in caplog.text

        await self._poll(coordinator)  # still unavailable: nothing to send
        assert len(sent) == 1

        states["switch.w"] = "off"
        await self._poll(coordinator)
        assert sent[1:] == [("turn_on", ["switch.w"])]

        states["switch.w"] = "off"  # turned off by hand afterwards: left alone
        await self._poll(coordinator)
        assert len(sent) == 2

    async def test_a_switch_not_loaded_yet_is_set_too(self, states):
        del states["switch.w"]
        coordinator, sent, _failing = self._setup(states)
        await coordinator.async_refresh_schedulers()

        states["switch.w"] = "off"
        await self._poll(coordinator)

        assert ("turn_on", ["switch.w"]) in sent

    async def test_a_failed_call_is_tried_again(self, states):
        states["switch.w"] = "off"
        states["switch.h"] = "off"
        coordinator, sent, failing = self._setup(states, fail=True)
        await coordinator.async_refresh_schedulers()
        sent.clear()
        failing[0] = False

        await self._poll(coordinator)

        # switch.h already reads off: only the one in the wrong state is sent again.
        assert sent == [("turn_on", ["switch.w"])]

    async def test_the_mode_in_force_when_it_comes_back_decides(self, states):
        coordinator, sent, _failing = self._setup(states)
        await coordinator.async_refresh_schedulers()
        set_day_mode(coordinator, "Maison")
        await coordinator.async_refresh_schedulers()
        sent.clear()
        coordinator._override_until = self.WEDNESDAY + timedelta(hours=1)

        states["switch.w"] = "on"
        await self._poll(coordinator)

        assert sent == [("turn_off", ["switch.w"])]

    async def test_a_restart_keeps_the_switches_to_set(self, states):
        coordinator, _sent, _failing = self._setup(states)
        await coordinator.async_refresh_schedulers()
        saved = coordinator._store.async_save.call_args.args[0]
        assert saved["pending_switches"] == ["switch.w"]

        restarted, sent, _failing = self._setup(states)
        restarted._store.async_load = AsyncMock(return_value=saved)
        await restarted.async_restore_state()
        states["switch.w"] = "off"
        await self._poll(restarted)

        assert sent == [("turn_on", ["switch.w"])]


# ---------------------------------------------------------------------------
# ha-chauffage
# ---------------------------------------------------------------------------

_CONTROL = {"climate.salon": "switch.salon_pilotage", "climate.bureau": "switch.bureau_pilotage"}
_TABLE = {
    "work": {"heating": "travail_hiver", "cooling": "travail_ete"},
    "home": {"heating": "maison_hiver"},
}


class TestChauffage:
    """HomeShift activates ha-chauffage's schedule, and pauses it in the Off thermostat mode."""

    def _setup(self, states: dict | None = None, active: str = "normal", rules_choice=None, loaded=True):
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.services.has_service = MagicMock(return_value=loaded)
        all_states = {
            "switch.salon_pilotage": _switch("on"),
            "switch.bureau_pilotage": _switch("on"),
            "climate.salon": _climate("heat"),
            "climate.bureau": _climate("heat"),
        } | (states or {})
        hass.states.get.side_effect = all_states.get
        coordinator = HomeShiftCoordinator(hass, make_mock_entry(chauffage_schedules=_TABLE))
        coordinator._store = MagicMock(async_save=AsyncMock())
        info = {"schedules": [], "active_schedule": active, "rules_choice": rules_choice, "default_schedule": None}
        patches = (
            patch("custom_components.homeshift.coordinator.control_switches", return_value=dict(_CONTROL)),
            patch("custom_components.homeshift.coordinator.async_get_schedules", AsyncMock(return_value=info)),
        )
        for p in patches:
            p.start()
        self._patches = patches
        return hass, coordinator

    def teardown_method(self):
        for p in getattr(self, "_patches", ()):
            p.stop()

    @staticmethod
    def _calls(hass, domain, service):
        return [c.args[2] for c in hass.services.async_call.call_args_list if c.args[:2] == (domain, service)]

    async def test_the_day_mode_and_thermostat_mode_pick_the_schedule(self):
        hass, coordinator = self._setup()
        set_day_mode(coordinator, "Travail")
        await coordinator.async_set_thermostat_mode("Climatisation")
        assert self._calls(hass, "chauffage", "activate_schedule") == [{"schedule": "travail_ete"}]

    async def test_a_day_mode_change_activates_its_schedule(self):
        hass, coordinator = self._setup()
        coordinator._thermostat_mode = "Chauffage"
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 3, 12, 9, 0, 0)
            await coordinator.async_set_day_mode("Maison")
        assert self._calls(hass, "chauffage", "activate_schedule") == [{"schedule": "maison_hiver"}]

    async def test_the_active_schedule_is_not_activated_again(self):
        hass, coordinator = self._setup(active="travail_hiver")
        set_day_mode(coordinator, "Travail")
        await coordinator.async_set_thermostat_mode("Chauffage")
        assert self._calls(hass, "chauffage", "activate_schedule") == []

    async def test_an_empty_cell_keeps_the_active_schedule(self):
        hass, coordinator = self._setup()
        set_day_mode(coordinator, "Maison")
        await coordinator.async_set_thermostat_mode("Ventilation")
        assert self._calls(hass, "chauffage", "activate_schedule") == []

    async def test_activation_rules_do_not_stop_homeshift(self):
        hass, coordinator = self._setup(rules_choice="tempo")
        set_day_mode(coordinator, "Travail")
        await coordinator.async_set_thermostat_mode("Chauffage")
        assert self._calls(hass, "chauffage", "activate_schedule") == [{"schedule": "travail_hiver"}]

    async def test_off_pauses_the_thermostats_and_turns_them_off(self):
        hass, coordinator = self._setup()
        set_day_mode(coordinator, "Travail")
        await coordinator.async_set_thermostat_mode("Eteint")
        assert self._calls(hass, "switch", "turn_off") == [
            {"entity_id": ["switch.bureau_pilotage", "switch.salon_pilotage"]}
        ]
        assert [c["entity_id"] for c in self._calls(hass, "climate", "set_hvac_mode")] == ["climate.bureau", "climate.salon"]
        assert self._calls(hass, "chauffage", "activate_schedule") == []
        assert coordinator._chauffage_paused == ["switch.bureau_pilotage", "switch.salon_pilotage"]
        saved = coordinator._store.async_save.call_args[0][0]
        assert saved["chauffage_paused"] == ["switch.bureau_pilotage", "switch.salon_pilotage"]

    async def test_leaving_off_activates_then_resumes_only_what_homeshift_paused(self):
        hass, coordinator = self._setup(
            {"switch.salon_pilotage": _switch("off"), "switch.bureau_pilotage": _switch("off")}
        )
        coordinator._thermostat_mode = "Eteint"
        coordinator._chauffage_paused = ["switch.salon_pilotage"]  # the bureau was paused by hand
        set_day_mode(coordinator, "Travail")

        await coordinator.async_set_thermostat_mode("Chauffage")

        services = [c.args[:2] for c in hass.services.async_call.call_args_list]
        assert services.index(("chauffage", "activate_schedule")) < services.index(("switch", "turn_on"))
        assert self._calls(hass, "switch", "turn_on") == [{"entity_id": ["switch.salon_pilotage"]}]
        assert coordinator._chauffage_paused == []

    async def test_the_paused_thermostats_survive_a_restart(self):
        hass, coordinator = self._setup()
        coordinator._store = MagicMock(async_load=AsyncMock(return_value={"chauffage_paused": ["switch.salon_pilotage"]}))
        await coordinator.async_restore_state()
        assert coordinator._chauffage_paused == ["switch.salon_pilotage"]

    async def test_without_ha_chauffage_nothing_is_called(self):
        hass, coordinator = self._setup(loaded=False)
        set_day_mode(coordinator, "Travail")
        await coordinator.async_set_thermostat_mode("Eteint")
        assert self._calls(hass, "switch", "turn_off") == []
        assert self._calls(hass, "climate", "set_hvac_mode") == []

    async def test_an_unavailable_or_off_climate_is_not_set(self):
        hass, coordinator = self._setup({"climate.salon": _climate("off"), "climate.bureau": _climate("unavailable")})
        set_day_mode(coordinator, "Travail")
        await coordinator.async_set_thermostat_mode("Eteint")
        assert self._calls(hass, "climate", "set_hvac_mode") == []


def _switch(state: str) -> MagicMock:
    mock = MagicMock()
    mock.state = state
    mock.attributes = {}
    return mock


def _climate(hvac: str) -> MagicMock:
    mock = MagicMock()
    mock.state = hvac
    mock.attributes = {"hvac_modes": ["off", "heat", "cool", "fan_only"]}
    return mock


# ---------------------------------------------------------------------------
# State persistence (async_restore_state / _async_save_state)
# ---------------------------------------------------------------------------

class TestStatePersistence:
    """Verify coordinator persists and restores day_mode and thermostat_mode."""

    def _make_store(self, stored_data: dict | None) -> MagicMock:
        """Return a mock Store that returns stored_data on async_load."""
        store = MagicMock()
        store.async_load = AsyncMock(return_value=stored_data)
        store.async_save = AsyncMock()
        return store

    async def test_restore_state_sets_day_mode_from_stored_key(self):
        """async_restore_state() maps stored day_mode_key to the correct display value."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        mock_store = self._make_store({"day_mode_key": "remote", "thermostat_mode_key": "off"})
        coordinator._store = mock_store

        await coordinator.async_restore_state()

        assert coordinator.day_mode == "Télétravail"

    async def test_restore_state_sets_thermostat_mode_from_stored_key(self):
        """async_restore_state() maps stored thermostat_mode_key to the correct display value."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        mock_store = self._make_store({"day_mode_key": "work", "thermostat_mode_key": "heating"})
        coordinator._store = mock_store

        await coordinator.async_restore_state()

        assert coordinator.thermostat_mode == "Chauffage"
        assert coordinator.thermostat_mode_key == "heating"

    async def test_restore_state_no_stored_data_uses_defaults(self):
        """async_restore_state() leaves defaults untouched when storage is empty."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        initial_day = coordinator.day_mode
        initial_thermo = coordinator.thermostat_mode
        mock_store = self._make_store(None)
        coordinator._store = mock_store

        await coordinator.async_restore_state()

        assert coordinator.day_mode == initial_day
        assert coordinator.thermostat_mode == initial_thermo

    async def test_restore_state_unknown_key_ignored(self):
        """async_restore_state() ignores keys not present in the current mode map."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        initial_day = coordinator.day_mode
        mock_store = self._make_store({"day_mode_key": "unknown_key", "thermostat_mode_key": "off"})
        coordinator._store = mock_store

        await coordinator.async_restore_state()

        # Unknown day_mode_key is ignored; thermostat_mode key is still restored
        assert coordinator.day_mode == initial_day
        assert coordinator.thermostat_mode == "Eteint"

    async def test_a_running_manual_override_survives_a_restart(self):
        """Override 120 min then a restart: the first sync must not undo the manual choice."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry(override_duration=120))
        coordinator._store = self._make_store(None)
        now = datetime(2026, 3, 4, 10, 0, 0, tzinfo=UTC)  # Wednesday

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = now
            await coordinator.async_set_day_mode("Maison")
        saved = coordinator._store.async_save.call_args.args[0]
        assert saved["override_until"] == "2026-03-04T12:00:00+00:00"

        restarted = HomeShiftCoordinator(hass, make_mock_entry(override_duration=120))
        restarted._store = self._make_store(saved)
        hass.states.get.return_value = make_calendar_state(state="off")
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = now + timedelta(minutes=5)
            mock_dt.parse_datetime.side_effect = datetime.fromisoformat
            await restarted.async_restore_state()
            await restarted.async_update_data()

        assert restarted.override_until == datetime(2026, 3, 4, 12, 0, 0, tzinfo=UTC)
        assert restarted.day_mode == "Maison"

    async def test_an_expired_override_is_not_restored(self):
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        coordinator._store = self._make_store(
            {"day_mode_key": "home", "override_until": "2026-03-04T12:00:00+00:00"}
        )

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 3, 4, 12, 30, 0, tzinfo=UTC)
            mock_dt.parse_datetime.side_effect = datetime.fromisoformat
            await coordinator.async_restore_state()

        assert coordinator.override_until is None

    async def test_restore_state_handles_load_error_gracefully(self):
        """async_restore_state() does not raise when storage load fails."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        initial_day = coordinator.day_mode
        mock_store = MagicMock()
        mock_store.async_load = AsyncMock(side_effect=OSError("disk error"))
        coordinator._store = mock_store

        # Should not raise
        await coordinator.async_restore_state()
        assert coordinator.day_mode == initial_day

    async def test_save_state_called_on_manual_day_mode_change(self):
        """_async_save_state() is awaited after async_set_day_mode()."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        mock_store = MagicMock()
        mock_store.async_save = AsyncMock()
        coordinator._store = mock_store

        await coordinator.async_set_day_mode("Télétravail")

        mock_store.async_save.assert_called_once()
        saved = mock_store.async_save.call_args[0][0]
        assert saved["day_mode_key"] == "remote"

    async def test_save_state_called_on_manual_thermostat_mode_change(self):
        """_async_save_state() is awaited after async_set_thermostat_mode()."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        mock_store = MagicMock()
        mock_store.async_save = AsyncMock()
        coordinator._store = mock_store

        await coordinator.async_set_thermostat_mode("Chauffage")

        mock_store.async_save.assert_called_once()
        saved = mock_store.async_save.call_args[0][0]
        assert saved["thermostat_mode_key"] == "heating"

    async def test_save_state_called_on_auto_mode_change(self):
        """_async_save_state() is awaited when auto-update changes day_mode."""
        hass = make_mock_hass()
        hass.states.get.return_value = make_calendar_state(
            state="on",
            message="Télétravail",
            start_time="2026-03-04 00:00:00",
            end_time="2026-03-05 00:00:00",
        )
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        set_day_mode(coordinator, "Maison")  # Start with a different mode
        mock_store = MagicMock()
        mock_store.async_save = AsyncMock()
        coordinator._store = mock_store

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 3, 4, 10, 0, 0)  # Wednesday
            await coordinator.async_update_data()

        # Day mode should have changed (auto-update), triggering a save
        assert coordinator.day_mode == "Télétravail"
        mock_store.async_save.assert_called_once()


# ---------------------------------------------------------------------------
# Early switch tests
# ---------------------------------------------------------------------------

def _mock_get_events(calendar_entity: str, events: list[dict]):
    """Return an AsyncMock that simulates calendar.get_events returning `events`."""
    return AsyncMock(return_value={calendar_entity: {"events": events}})


class TestEventsReportedInAnotherTimeZone:
    """Event times in UTC are read as the local wall-clock time they stand for."""

    def test_an_aware_event_is_converted_to_the_local_zone(self):
        from zoneinfo import ZoneInfo

        from custom_components.homeshift.coordinator import _parse_event_dt

        paris = ZoneInfo("Europe/Paris")
        parsed = _parse_event_dt("2026-03-11T08:00:00+00:00", paris)
        assert parsed is not None
        assert (parsed.hour, parsed.tzinfo) == (9, paris)

    async def test_a_utc_event_running_locally_sets_the_mode(self):
        """Remote work 13:00-17:00 UTC is 14:00-18:00 in Paris: at 13:30 Paris it has not started."""
        from zoneinfo import ZoneInfo

        paris = ZoneInfo("Europe/Paris")
        hass = make_mock_hass()
        entry = make_mock_entry(early_switch_minutes=20)
        hass.states.get.return_value = make_calendar_state(state="off")
        hass.services.async_call = _mock_get_events(
            "calendar.teletravail",
            [{"summary": "Télétravail", "start": "2026-03-11T13:00:00+00:00", "end": "2026-03-11T17:00:00+00:00"}],
        )
        coordinator = HomeShiftCoordinator(hass, entry)

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            # 13:30 in Paris: 30 min before the local start, outside the 20 min early window.
            # Read naively as 13:00-17:00 it would look already started, and the 13:40 switch would be missed.
            mock_dt.now.return_value = datetime(2026, 3, 11, 13, 30, 0, tzinfo=paris)
            await coordinator.async_update_data()

        assert coordinator.day_mode == "Travail"
        assert coordinator.next_mode_at == datetime(2026, 3, 11, 13, 40, 0, tzinfo=paris)

class TestTheStartOfAnAnticipatedEvent:
    """next_event_start tells an anticipated event from a change at its own time."""

    async def _coordinator(self, events: list[dict], now: datetime) -> HomeShiftCoordinator:
        hass = make_mock_hass()
        hass.states.get.return_value = make_calendar_state(state="off")
        hass.services.async_call = _mock_get_events("calendar.teletravail", events)
        coordinator = HomeShiftCoordinator(hass, make_mock_entry(early_switch_minutes=60))
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = now
            await coordinator.async_update_data()
        return coordinator

    async def test_an_event_switched_to_early(self):
        event = {"summary": "Télétravail", "start": "2026-03-12T14:00:00", "end": "2026-03-12T18:00:00"}

        coordinator = await self._coordinator([event], datetime(2026, 3, 11, 9, 0))

        assert coordinator.next_mode_at == datetime(2026, 3, 12, 13, 0)
        assert coordinator.next_event_start == datetime(2026, 3, 12, 14, 0)

    async def test_the_weekend(self):
        coordinator = await self._coordinator([], datetime(2026, 3, 13, 9, 0))  # Friday

        assert coordinator.next_mode_at == datetime(2026, 3, 14, 0, 0)
        assert coordinator.next_event_start is None

    async def test_an_all_day_event(self):
        event = {"summary": "Télétravail", "start": "2026-03-12", "end": "2026-03-13"}

        coordinator = await self._coordinator([event], datetime(2026, 3, 11, 9, 0))

        assert coordinator.next_mode_at == datetime(2026, 3, 12, 0, 0)
        assert coordinator.next_event_start is None


class TestEarlySwitch:
    """Verify the early_switch_minutes feature pre-activates timed events."""

    async def test_early_switch_activates_before_timed_event(self):
        """Calendar off; timed event starts in 90 min; early_switch=120 → mode switches now."""
        hass = make_mock_hass()
        entry = make_mock_entry(early_switch_minutes=120)
        hass.states.get.return_value = make_calendar_state(state="off")
        hass.services.async_call = _mock_get_events(
            "calendar.teletravail",
            [{"summary": "Télétravail", "start": "2026-03-11T14:00:00", "end": "2026-03-11T18:00:00"}],
        )
        coordinator = HomeShiftCoordinator(hass, entry)

        now = datetime(2026, 3, 11, 12, 0, 0)  # 90 min before 14:00
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = now
            await coordinator.async_update_data()

        assert coordinator.day_mode == "Télétravail"

    async def test_early_switch_not_active_outside_window(self):
        """Event starts in 3h; early_switch=120 → still too far out, no pre-activation."""
        hass = make_mock_hass()
        entry = make_mock_entry(early_switch_minutes=120)
        hass.states.get.return_value = make_calendar_state(state="off")
        hass.services.async_call = _mock_get_events(
            "calendar.teletravail",
            [{"summary": "Télétravail", "start": "2026-03-11T15:00:00", "end": "2026-03-11T18:00:00"}],
        )
        coordinator = HomeShiftCoordinator(hass, entry)

        now = datetime(2026, 3, 11, 12, 0, 0)  # 3 h before 15:00
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = now
            await coordinator.async_update_data()

        assert coordinator.day_mode == "Travail"  # default, no early switch

    async def test_early_switch_does_not_activate_for_allday_event(self):
        """All-day event (date-only start); early_switch=120 → no pre-activation."""
        hass = make_mock_hass()
        entry = make_mock_entry(early_switch_minutes=120)
        hass.states.get.return_value = make_calendar_state(state="off")
        hass.services.async_call = _mock_get_events(
            "calendar.teletravail",
            # All-day event: start has no 'T' time separator
            [{"summary": "Télétravail", "start": "2026-03-12", "end": "2026-03-13"}],
        )
        coordinator = HomeShiftCoordinator(hass, entry)

        now = datetime(2026, 3, 11, 23, 0, 0)  # within 120 min of midnight → all-day ignored
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = now
            await coordinator.async_update_data()

        assert coordinator.day_mode == "Travail"  # no early switch for all-day

    async def test_early_switch_zero_no_effect(self):
        """early_switch=0 (disabled): timed event in 30 min, no pre-activation."""
        hass = make_mock_hass()
        entry = make_mock_entry(early_switch_minutes=0)
        hass.states.get.return_value = make_calendar_state(state="off")
        hass.services.async_call = _mock_get_events(
            "calendar.teletravail",
            [{"summary": "Télétravail", "start": "2026-03-11T14:00:00", "end": "2026-03-11T18:00:00"}],
        )
        coordinator = HomeShiftCoordinator(hass, entry)

        now = datetime(2026, 3, 11, 13, 30, 0)  # 30 min before event
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = now
            await coordinator.async_update_data()

        assert coordinator.day_mode == "Travail"

    async def test_next_mode_at_reflects_early_switch(self):
        """next_mode_at = event_start - early_switch_minutes for a timed event."""
        hass = make_mock_hass()
        entry = make_mock_entry(early_switch_minutes=120)
        hass.states.get.return_value = make_calendar_state(state="off")
        hass.services.async_call = _mock_get_events(
            "calendar.teletravail",
            [{"summary": "Télétravail", "start": "2026-03-11T14:00:00", "end": "2026-03-11T18:00:00"}],
        )
        coordinator = HomeShiftCoordinator(hass, entry)

        now = datetime(2026, 3, 11, 9, 0, 0)  # before the early window
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = now
            await coordinator.async_update_data()

        # next_mode_at should be 14:00 - 120 min = 12:00
        assert coordinator.next_mode_at == datetime(2026, 3, 11, 12, 0, 0)
        assert coordinator.next_mode_predicted == "Télétravail"

    async def test_next_mode_at_allday_not_shifted(self):
        """All-day event: next_mode_at is not shifted by early_switch."""
        hass = make_mock_hass()
        entry = make_mock_entry(early_switch_minutes=120)
        hass.states.get.return_value = make_calendar_state(state="off")
        hass.services.async_call = _mock_get_events(
            "calendar.teletravail",
            [{"summary": "Télétravail", "start": "2026-03-13", "end": "2026-03-14"}],
        )
        coordinator = HomeShiftCoordinator(hass, entry)

        # Friday 10:00 — all-day event on Saturday; early switch should not shift it
        now = datetime(2026, 3, 13, 10, 0, 0)  # Saturday all-day event already active
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = now
            await coordinator.async_update_data()

        # All-day events start at midnight (parsed as 00:00:00 from date-only string)
        # The event is active now, so next change is when it ends (Sunday midnight)
        assert coordinator.next_mode_at is not None
        assert coordinator.next_mode_at.hour == 0 and coordinator.next_mode_at.minute == 0

class TestEarlySwitchDuringAnUnmappedEvent:
    """A birthday shown all day does not hold back the early switch."""

    REMOTE = {"summary": "Télétravail", "start": "2026-03-11T14:00:00", "end": "2026-03-11T18:00:00"}
    BIRTHDAY = {"summary": "Anniversaire", "start": "2026-03-11", "end": "2026-03-12"}

    async def _mode_at_13(self, message: str, events: list[dict]) -> HomeShiftCoordinator:
        hass = make_mock_hass()
        running = make_calendar_state(
            state="on", message=message, start_time="2026-03-11 00:00:00", end_time="2026-03-12 00:00:00"
        )
        off = make_calendar_state(state="off")
        hass.states.get.side_effect = lambda entity_id: running if entity_id == "calendar.teletravail" else off
        hass.services.async_call = _mock_get_events("calendar.teletravail", events)
        coordinator = HomeShiftCoordinator(hass, make_mock_entry(early_switch_minutes=120))
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 3, 11, 13, 0, 0)  # Wednesday
            await coordinator.async_update_data()
        return coordinator

    async def test_the_mapped_event_is_switched_to_early(self):
        coordinator = await self._mode_at_13("Anniversaire", [self.BIRTHDAY, self.REMOTE])

        assert coordinator.day_mode == "Télétravail"
        # The sensors keep showing the event that is running.
        assert coordinator._current_event == "Anniversaire"

    async def test_an_unmapped_event_coming_up_changes_nothing(self):
        dentist = {"summary": "Dentiste", "start": "2026-03-11T14:00:00", "end": "2026-03-11T15:00:00"}

        assert (await self._mode_at_13("Anniversaire", [self.BIRTHDAY, dentist])).day_mode == "Travail"

    async def test_a_mapped_event_running_is_not_cut_short(self):
        holidays = {"summary": "Vacances", "start": "2026-03-11", "end": "2026-03-12"}

        before = await self._mode_at_13("Vacances", [holidays])
        with_remote = await self._mode_at_13("Vacances", [holidays, self.REMOTE])

        assert before.day_mode == with_remote.day_mode == "Maison"


# ---------------------------------------------------------------------------
# Cover heat control
# ---------------------------------------------------------------------------

class TestCoverHeatControl:
    """Verify CoverManager.async_check_heat_protection closes covers when conditions are met.

    Heat protection's active window is derived from cover_open_time/daily_close_time
    (normally computed by Daily Cover Schedule) — tests set these directly on the
    CoverManager instance rather than going through async_compute_daily_schedule.
    """

    def _make_entry(self, cover_entities=None, temp_sensor="sensor.temp", threshold=30.0, cover_action=None, my_button=None):
        from custom_components.homeshift.const import (
            CONF_COVER_ENTITIES,
            CONF_COVER_TEMP_SENSOR,
            CONF_COVER_TEMP_THRESHOLD,
            CONF_COVER_ACTION,
            CONF_COVER_MY_BUTTON,
        )

        entry = make_mock_entry()
        entry.options = {
            CONF_COVER_ENTITIES: cover_entities or ["cover.volet_salon"],
            CONF_COVER_TEMP_SENSOR: temp_sensor,
            CONF_COVER_TEMP_THRESHOLD: threshold,
        }
        if cover_action is not None:
            entry.options[CONF_COVER_ACTION] = cover_action
        if my_button is not None:
            entry.options[CONF_COVER_MY_BUTTON] = my_button
        return entry

    def _make_coordinator(self, hass, entry, open_time="08:00", close_time="20:00"):
        coordinator = HomeShiftCoordinator(hass, entry)
        coordinator._cover_manager.cover_open_time = open_time
        coordinator._cover_manager.daily_close_time = close_time
        return coordinator

    def _temp_state(self, temperature: float):
        state = MagicMock()
        state.state = str(temperature)
        return state

    async def test_close_cover_called_when_hot_and_in_window(self):
        """cover.close_cover is called by default when temperature > threshold inside the window."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        entry = self._make_entry(threshold=30.0)

        def _get_state(entity_id):
            if entity_id == "sensor.temp":
                return self._temp_state(35.0)
            return make_calendar_state(state="off")

        hass.states.get.side_effect = _get_state

        coordinator = self._make_coordinator(hass, entry, open_time="08:00", close_time="20:00")
        now = datetime(2026, 7, 1, 14, 0, 0)

        await coordinator._cover_manager.async_check_heat_protection(now)

        hass.services.async_call.assert_called_once()
        call = hass.services.async_call.call_args
        assert call.args[0] == "cover"
        assert call.args[1] == "close_cover"
        assert "cover.volet_salon" in call.args[2]["entity_id"]

    async def test_stop_cover_called_when_configured_and_hot(self):
        """cover.stop_cover is called when configured explicitly and temperature > threshold."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        entry = self._make_entry(threshold=30.0, cover_action="stop_cover")

        def _get_state(entity_id):
            if entity_id == "sensor.temp":
                return self._temp_state(35.0)
            return make_calendar_state(state="off")

        hass.states.get.side_effect = _get_state

        coordinator = self._make_coordinator(hass, entry, open_time="08:00", close_time="20:00")
        now = datetime(2026, 7, 1, 14, 0, 0)

        await coordinator._cover_manager.async_check_heat_protection(now)

        hass.services.async_call.assert_called_once()
        call = hass.services.async_call.call_args
        assert call.args[0] == "cover"
        assert call.args[1] == "stop_cover"
        assert "cover.volet_salon" in call.args[2]["entity_id"]

    async def test_my_position_button_pressed_when_configured_and_hot(self):
        """button.press is called on the My button entity when it is configured and hot, regardless of cover_action."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        entry = self._make_entry(
            threshold=30.0,
            my_button="button.volet_salon_my_position",
            # cover_action deliberately left as default close_cover — button takes priority
        )

        def _get_state(entity_id):
            if entity_id == "sensor.temp":
                return self._temp_state(35.0)
            return make_calendar_state(state="off")

        hass.states.get.side_effect = _get_state

        coordinator = self._make_coordinator(hass, entry, open_time="08:00", close_time="20:00")
        now = datetime(2026, 7, 1, 14, 0, 0)

        await coordinator._cover_manager.async_check_heat_protection(now)

        hass.services.async_call.assert_called_once()
        call = hass.services.async_call.call_args
        assert call.args[0] == "button"
        assert call.args[1] == "press"
        assert call.args[2]["entity_id"] == "button.volet_salon_my_position"

    async def test_my_position_button_overrides_stop_cover_action(self):
        """button.press is used even when cover_action=stop_cover if a My button is configured."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        entry = self._make_entry(
            threshold=30.0,
            cover_action="stop_cover",
            my_button="button.volet_salon_my_position",
        )

        def _get_state(entity_id):
            if entity_id == "sensor.temp":
                return self._temp_state(35.0)
            return make_calendar_state(state="off")

        hass.states.get.side_effect = _get_state

        coordinator = self._make_coordinator(hass, entry, open_time="08:00", close_time="20:00")
        now = datetime(2026, 7, 1, 14, 0, 0)

        await coordinator._cover_manager.async_check_heat_protection(now)

        hass.services.async_call.assert_called_once()
        call = hass.services.async_call.call_args
        assert call.args[0] == "button"
        assert call.args[1] == "press"

    async def test_no_call_when_below_threshold(self):
        """cover.stop_cover is NOT called when temperature is below threshold."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        entry = self._make_entry(threshold=30.0)

        def _get_state(entity_id):
            if entity_id == "sensor.temp":
                return self._temp_state(25.0)
            return make_calendar_state(state="off")

        hass.states.get.side_effect = _get_state

        coordinator = self._make_coordinator(hass, entry, open_time="08:00", close_time="20:00")
        now = datetime(2026, 7, 1, 14, 0, 0)

        await coordinator._cover_manager.async_check_heat_protection(now)

        hass.services.async_call.assert_not_called()

    async def test_no_call_outside_time_window(self):
        """cover.stop_cover is NOT called when current time is outside the window."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        entry = self._make_entry(threshold=30.0)

        def _get_state(entity_id):
            if entity_id == "sensor.temp":
                return self._temp_state(35.0)
            return make_calendar_state(state="off")

        hass.states.get.side_effect = _get_state

        coordinator = self._make_coordinator(hass, entry, open_time="08:00", close_time="18:00")
        # 19:00 — outside the 08:00–18:00 window
        now = datetime(2026, 7, 1, 19, 0, 0)

        await coordinator._cover_manager.async_check_heat_protection(now)

        hass.services.async_call.assert_not_called()

    async def test_no_call_when_daily_schedule_not_configured(self):
        """cover.close_cover is NOT called when cover_open_time/daily_close_time haven't been computed."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        entry = self._make_entry(threshold=30.0)

        def _get_state(entity_id):
            if entity_id == "sensor.temp":
                return self._temp_state(35.0)
            return make_calendar_state(state="off")

        hass.states.get.side_effect = _get_state

        # Daily Cover Schedule not configured: cover_open_time/daily_close_time stay None
        coordinator = HomeShiftCoordinator(hass, entry)
        now = datetime(2026, 7, 1, 14, 0, 0)

        await coordinator._cover_manager.async_check_heat_protection(now)

        hass.services.async_call.assert_not_called()

    async def test_no_call_when_no_cover_entities_configured(self):
        """cover.stop_cover is NOT called when no cover entities are configured."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        # No cover config: use plain entry without cover settings
        entry = make_mock_entry()

        hass.states.get.return_value = make_calendar_state(state="off")
        coordinator = self._make_coordinator(hass, entry, open_time="08:00", close_time="20:00")
        now = datetime(2026, 7, 1, 14, 0, 0)

        await coordinator._cover_manager.async_check_heat_protection(now)

        hass.services.async_call.assert_not_called()

    async def test_no_call_when_temp_sensor_unavailable(self):
        """cover.stop_cover is NOT called when the temperature sensor is missing."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        entry = self._make_entry(threshold=30.0)

        # Return None for the sensor
        hass.states.get.return_value = None

        coordinator = self._make_coordinator(hass, entry, open_time="08:00", close_time="20:00")
        now = datetime(2026, 7, 1, 14, 0, 0)

        await coordinator._cover_manager.async_check_heat_protection(now)

        hass.services.async_call.assert_not_called()

    async def test_stays_closed_after_temperature_drops(self):
        """Once closed for heat, the cover is left alone even if it cools back down the same day."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        entry = self._make_entry(threshold=30.0)

        temps = {"value": 35.0}

        def _get_state(entity_id):
            if entity_id == "sensor.temp":
                return self._temp_state(temps["value"])
            return make_calendar_state(state="off")

        hass.states.get.side_effect = _get_state

        coordinator = self._make_coordinator(hass, entry, open_time="08:00", close_time="20:00")

        # 11:00 — hot, closes
        await coordinator._cover_manager.async_check_heat_protection(datetime(2026, 7, 1, 11, 0, 0))
        assert coordinator._cover_manager._heat_closed is True

        # 14:00 — cooled down, but heat protection never reopens on its own
        temps["value"] = 20.0
        await coordinator._cover_manager.async_check_heat_protection(datetime(2026, 7, 1, 14, 0, 0))

        hass.services.async_call.assert_called_once()  # only the original close, nothing else
        assert coordinator._cover_manager._heat_closed is True


# ---------------------------------------------------------------------------
# Proactive forecast-based close
# ---------------------------------------------------------------------------

class TestCoverProactiveClose:
    """Verify CoverManager closes covers ahead of time based on the weather forecast."""

    def _make_entry(self, forecast_threshold=28.0, weather_entity="weather.home"):
        from custom_components.homeshift.const import (
            CONF_COVER_ENTITIES,
            CONF_COVER_TEMP_SENSOR,
            CONF_COVER_TEMP_THRESHOLD,
            CONF_COVER_WEATHER_ENTITY,
            CONF_COVER_FORECAST_THRESHOLD,
        )

        entry = make_mock_entry()
        entry.options = {
            CONF_COVER_ENTITIES: ["cover.volet_salon"],
            CONF_COVER_TEMP_SENSOR: "sensor.temp",
            CONF_COVER_TEMP_THRESHOLD: 99.0,  # keep the reactive path from firing in these tests
        }
        if weather_entity is not None:
            entry.options[CONF_COVER_WEATHER_ENTITY] = weather_entity
        if forecast_threshold is not None:
            entry.options[CONF_COVER_FORECAST_THRESHOLD] = forecast_threshold
        return entry

    def _make_coordinator(self, hass, entry, open_time="08:35", close_time="18:00"):
        coordinator = HomeShiftCoordinator(hass, entry)
        coordinator._cover_manager.cover_open_time = open_time
        coordinator._cover_manager.daily_close_time = close_time
        return coordinator

    def _forecast_side_effect(self, forecast_temp):
        def _side_effect(domain, service, data=None, **kwargs):
            if domain == "weather" and service == "get_forecasts":
                return {data["entity_id"]: {"forecast": [{"temperature": forecast_temp}]}}
            return None
        return _side_effect

    async def test_closes_when_forecast_exceeds_threshold_at_open_time(self):
        """Covers close proactively when the forecast high exceeds the threshold at cover_open_time."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock(side_effect=self._forecast_side_effect(32.0))
        entry = self._make_entry(forecast_threshold=28.0)
        hass.states.get.side_effect = lambda entity_id: self._temp_state(20.0) if entity_id == "sensor.temp" else make_calendar_state(state="off")

        coordinator = self._make_coordinator(hass, entry, open_time="08:35")
        now = datetime(2026, 7, 1, 8, 35, 0)

        await coordinator._cover_manager.async_check_heat_protection(now)

        calls = hass.services.async_call.call_args_list
        assert any(c.args[0] == "weather" and c.args[1] == "get_forecasts" for c in calls)
        close_calls = [c for c in calls if c.args[0] == "cover" and c.args[1] == "close_cover"]
        assert len(close_calls) == 1
        assert "cover.volet_salon" in close_calls[0].args[2]["entity_id"]
        assert coordinator._cover_manager._heat_closed is True

    async def test_the_forecast_of_today_is_picked_by_its_date(self):
        """The list starts with yesterday's hot day; today's mild one decides: no close."""
        hass = make_mock_hass()

        async def _call(domain, service, data=None, **kwargs):
            if (domain, service) == ("weather", "get_forecasts"):
                return {
                    data["entity_id"]: {
                        "forecast": [
                            {"datetime": "2026-06-30T10:00:00+00:00", "temperature": 35.0},
                            {"datetime": "2026-07-01T10:00:00+00:00", "temperature": 22.0},
                        ]
                    }
                }
            return None

        hass.services.async_call = AsyncMock(side_effect=_call)
        entry = self._make_entry(forecast_threshold=28.0)
        hass.states.get.side_effect = lambda entity_id: self._temp_state(20.0) if entity_id == "sensor.temp" else make_calendar_state(state="off")
        coordinator = self._make_coordinator(hass, entry, open_time="08:35")

        await coordinator._cover_manager.async_check_heat_protection(datetime(2026, 7, 1, 8, 35, 0))

        assert not any(c.args[0] == "cover" for c in hass.services.async_call.call_args_list)
        assert coordinator._cover_manager._proactive_checked_date == date(2026, 7, 1)

    async def test_no_forecast_for_today_means_no_decision(self):
        """Only tomorrow is forecast: nothing is closed, and the check is retried later."""
        hass = make_mock_hass()

        async def _call(domain, service, data=None, **kwargs):
            if (domain, service) == ("weather", "get_forecasts"):
                return {data["entity_id"]: {"forecast": [{"datetime": "2026-07-02T10:00:00+00:00", "temperature": 35.0}]}}
            return None

        hass.services.async_call = AsyncMock(side_effect=_call)
        entry = self._make_entry(forecast_threshold=28.0)
        hass.states.get.side_effect = lambda entity_id: self._temp_state(20.0) if entity_id == "sensor.temp" else make_calendar_state(state="off")
        coordinator = self._make_coordinator(hass, entry, open_time="08:35")

        await coordinator._cover_manager.async_check_heat_protection(datetime(2026, 7, 1, 8, 35, 0))

        assert not any(c.args[0] == "cover" for c in hass.services.async_call.call_args_list)
        assert coordinator._cover_manager._proactive_checked_date is None

    async def test_no_close_when_forecast_below_threshold(self):
        """No cover action when the forecast high stays under the threshold."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock(side_effect=self._forecast_side_effect(24.0))
        entry = self._make_entry(forecast_threshold=28.0)
        hass.states.get.side_effect = lambda entity_id: self._temp_state(20.0) if entity_id == "sensor.temp" else make_calendar_state(state="off")

        coordinator = self._make_coordinator(hass, entry, open_time="08:35")
        now = datetime(2026, 7, 1, 8, 35, 0)

        await coordinator._cover_manager.async_check_heat_protection(now)

        calls = hass.services.async_call.call_args_list
        assert not any(c.args[0] == "cover" for c in calls)

    async def test_no_forecast_lookup_when_no_weather_entity_configured(self):
        """No weather.get_forecasts call when CONF_COVER_WEATHER_ENTITY is unset."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock(side_effect=self._forecast_side_effect(32.0))
        entry = self._make_entry(weather_entity=None)
        hass.states.get.side_effect = lambda entity_id: self._temp_state(20.0) if entity_id == "sensor.temp" else make_calendar_state(state="off")

        coordinator = self._make_coordinator(hass, entry, open_time="08:35")
        now = datetime(2026, 7, 1, 8, 35, 0)

        await coordinator._cover_manager.async_check_heat_protection(now)

        hass.services.async_call.assert_not_called()

    async def test_no_close_before_open_time(self):
        """No forecast lookup yet if now is before cover_open_time."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock(side_effect=self._forecast_side_effect(32.0))
        entry = self._make_entry(forecast_threshold=28.0)
        hass.states.get.side_effect = lambda entity_id: self._temp_state(20.0) if entity_id == "sensor.temp" else make_calendar_state(state="off")

        coordinator = self._make_coordinator(hass, entry, open_time="08:35")
        now = datetime(2026, 7, 1, 7, 0, 0)

        await coordinator._cover_manager.async_check_heat_protection(now)

        hass.services.async_call.assert_not_called()

    async def test_runs_once_per_day(self):
        """A second check on the same day does not repeat the forecast lookup or the close."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock(side_effect=self._forecast_side_effect(32.0))
        entry = self._make_entry(forecast_threshold=28.0)
        hass.states.get.side_effect = lambda entity_id: self._temp_state(20.0) if entity_id == "sensor.temp" else make_calendar_state(state="off")

        coordinator = self._make_coordinator(hass, entry, open_time="08:35")

        await coordinator._cover_manager.async_check_heat_protection(datetime(2026, 7, 1, 8, 35, 0))
        await coordinator._cover_manager.async_check_heat_protection(datetime(2026, 7, 1, 9, 0, 0))

        calls = hass.services.async_call.call_args_list
        forecast_calls = [c for c in calls if c.args[0] == "weather"]
        close_calls = [c for c in calls if c.args[0] == "cover" and c.args[1] == "close_cover"]
        assert len(forecast_calls) == 1
        assert len(close_calls) == 1

    def _temp_state(self, temperature: float):
        state = MagicMock()
        state.state = str(temperature)
        return state

class TestALateForecast:
    """The forecast answers late (weather provider down in the morning)."""

    def _manager(self, temperature: str = "20.0"):
        from custom_components.homeshift.const import (
            CONF_COVER_ENTITIES,
            CONF_COVER_TEMP_SENSOR,
            CONF_COVER_TEMP_THRESHOLD,
            CONF_COVER_WEATHER_ENTITY,
        )

        hass = make_mock_hass()
        states = {"sensor.temp": MagicMock(state=temperature), "cover.sud": MagicMock(state="open")}
        hass.states.get.side_effect = states.get
        forecast: list[dict] = []
        sent: list[str] = []

        async def _call(domain, service, data=None, **_kwargs):
            if domain == "weather":
                return {data["entity_id"]: {"forecast": list(forecast)}}
            sent.append(service)
            return None

        hass.services.async_call = AsyncMock(side_effect=_call)
        entry = make_mock_entry()
        entry.options = {
            CONF_COVER_ENTITIES: ["cover.sud"],
            CONF_COVER_TEMP_SENSOR: "sensor.temp",
            CONF_COVER_TEMP_THRESHOLD: 30.0,
            CONF_COVER_WEATHER_ENTITY: "weather.home",
        }
        manager = HomeShiftCoordinator(hass, entry)._cover_manager
        manager._async_save_state = AsyncMock()
        manager.cover_open_time, manager.daily_close_time = "08:00", "21:00"
        return manager, forecast, sent

    async def test_it_still_closes_the_cover_within_the_window(self):
        manager, forecast, sent = self._manager()
        await manager.async_check_heat_protection(datetime(2026, 7, 1, 8, 0))
        assert sent == []

        forecast.append({"temperature": 35.0})
        await manager.async_check_heat_protection(datetime(2026, 7, 1, 11, 0))

        assert sent == ["close_cover"]

    async def test_it_closes_nothing_after_the_evening_close(self):
        manager, forecast, sent = self._manager()
        forecast.append({"temperature": 35.0})

        await manager.async_check_heat_protection(datetime(2026, 7, 1, 21, 30))

        assert sent == []

    async def test_it_leaves_alone_a_cover_reopened_after_a_reactive_close(self):
        manager, forecast, sent = self._manager(temperature="34.0")
        await manager.async_check_heat_protection(datetime(2026, 7, 1, 11, 0))
        assert sent == ["close_cover"]

        forecast.append({"temperature": 35.0})  # the cover reads open: reopened by hand
        await manager.async_check_heat_protection(datetime(2026, 7, 1, 12, 0))

        assert sent == ["close_cover"]


# ---------------------------------------------------------------------------
# Cover manager state persistence (async_restore_state / _async_save_state)
# ---------------------------------------------------------------------------

class TestCoverPersistence:
    """Verify CoverManager persists and restores its cover-automation state."""

    def _make_store(self, stored_data: dict | None) -> MagicMock:
        """Return a mock Store that returns stored_data on async_load."""
        store = MagicMock()
        store.async_load = AsyncMock(return_value=stored_data)
        store.async_save = AsyncMock()
        return store

    async def test_restore_state_sets_heat_closed_and_proactive_date(self):
        """async_restore_state() restores heat_closed and proactive_checked_date."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        mock_store = self._make_store(
            {
                "heat_closed": True,
                "proactive_checked_date": "2026-07-01",
            }
        )
        coordinator._cover_manager._store = mock_store

        await coordinator._cover_manager.async_restore_state()

        assert coordinator._cover_manager._heat_closed is True
        assert coordinator._cover_manager._proactive_checked_date == date(2026, 7, 1)

    async def test_restore_state_sets_daily_schedule_dates(self):
        """async_restore_state() also restores the daily-schedule action dates."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        mock_store = self._make_store(
            {"daily_opened_date": "2026-07-01", "daily_closed_date": "2026-06-30"}
        )
        coordinator._cover_manager._store = mock_store

        await coordinator._cover_manager.async_restore_state()

        assert coordinator._cover_manager._daily_opened_date == date(2026, 7, 1)
        assert coordinator._cover_manager._daily_closed_date == date(2026, 6, 30)

    async def test_restore_state_no_stored_data_leaves_defaults(self):
        """async_restore_state() leaves defaults when storage is empty."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        mock_store = self._make_store(None)
        coordinator._cover_manager._store = mock_store

        await coordinator._cover_manager.async_restore_state()

        assert coordinator._cover_manager._heat_closed is False
        assert coordinator._cover_manager._proactive_checked_date is None

    async def test_restore_state_handles_load_error_gracefully(self):
        """async_restore_state() does not raise when storage load fails."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        mock_store = MagicMock()
        mock_store.async_load = AsyncMock(side_effect=OSError("disk error"))
        coordinator._cover_manager._store = mock_store

        # Should not raise
        await coordinator._cover_manager.async_restore_state()
        assert coordinator._cover_manager._heat_closed is False

    async def test_save_state_called_after_reactive_close(self):
        """_async_save_state() persists heat_closed=True after a reactive close."""
        from custom_components.homeshift.const import (
            CONF_COVER_ENTITIES,
            CONF_COVER_TEMP_SENSOR,
            CONF_COVER_TEMP_THRESHOLD,
        )

        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        entry = make_mock_entry()
        entry.options = {
            CONF_COVER_ENTITIES: ["cover.volet_salon"],
            CONF_COVER_TEMP_SENSOR: "sensor.temp",
            CONF_COVER_TEMP_THRESHOLD: 30.0,
        }
        temp_state = MagicMock()
        temp_state.state = "35.0"
        hass.states.get.side_effect = lambda entity_id: temp_state if entity_id == "sensor.temp" else make_calendar_state(state="off")

        coordinator = HomeShiftCoordinator(hass, entry)
        coordinator._cover_manager.cover_open_time = "08:00"
        coordinator._cover_manager.daily_close_time = "20:00"
        mock_store = MagicMock()
        mock_store.async_save = AsyncMock()
        coordinator._cover_manager._store = mock_store

        await coordinator._cover_manager.async_check_heat_protection(datetime(2026, 7, 1, 14, 0, 0))

        mock_store.async_save.assert_called_once()
        saved = mock_store.async_save.call_args[0][0]
        assert saved["heat_closed"] is True


# ---------------------------------------------------------------------------
# is_heat_protection_active (binary sensor logic)
# ---------------------------------------------------------------------------

class TestIsHeatProtectionActive:
    """Verify CoverManager.is_heat_protection_active returns correct bool/None values."""

    def _make_entry(self, threshold=30.0):
        from custom_components.homeshift.const import (
            CONF_COVER_ENTITIES, CONF_COVER_TEMP_SENSOR, CONF_COVER_TEMP_THRESHOLD,
        )
        entry = make_mock_entry()
        entry.options = {
            CONF_COVER_ENTITIES: ["cover.volet_salon"],
            CONF_COVER_TEMP_SENSOR: "sensor.temp",
            CONF_COVER_TEMP_THRESHOLD: threshold,
        }
        return entry

    def _make_coordinator(self, hass, entry, open_time="08:00", close_time="20:00"):
        coordinator = HomeShiftCoordinator(hass, entry)
        coordinator._cover_manager.cover_open_time = open_time
        coordinator._cover_manager.daily_close_time = close_time
        return coordinator

    def _temp_state(self, temperature: float):
        state = MagicMock()
        state.state = str(temperature)
        return state

    def test_returns_true_when_hot_and_in_window(self):
        """Returns True when temperature > threshold inside the window."""
        hass = make_mock_hass()
        hass.states.get.side_effect = lambda eid: self._temp_state(35.0) if eid == "sensor.temp" else make_calendar_state(state="off")
        coordinator = self._make_coordinator(hass, self._make_entry())

        result = coordinator._cover_manager.is_heat_protection_active(datetime(2026, 7, 1, 14, 0, 0))

        assert result is True

    def test_returns_false_when_cool_and_in_window(self):
        """Returns False when temperature <= threshold (within window)."""
        hass = make_mock_hass()
        hass.states.get.side_effect = lambda eid: self._temp_state(25.0) if eid == "sensor.temp" else make_calendar_state(state="off")
        coordinator = self._make_coordinator(hass, self._make_entry())

        result = coordinator._cover_manager.is_heat_protection_active(datetime(2026, 7, 1, 14, 0, 0))

        assert result is False

    def test_returns_false_when_outside_window(self):
        """Returns False when current time is outside the active window."""
        hass = make_mock_hass()
        hass.states.get.side_effect = lambda eid: self._temp_state(40.0) if eid == "sensor.temp" else make_calendar_state(state="off")
        coordinator = self._make_coordinator(hass, self._make_entry(), open_time="08:00", close_time="18:00")

        result = coordinator._cover_manager.is_heat_protection_active(datetime(2026, 7, 1, 19, 0, 0))

        assert result is False

    def test_returns_none_when_not_configured(self):
        """Returns None when no cover entities or temp sensor configured."""
        hass = make_mock_hass()
        hass.states.get.return_value = make_calendar_state(state="off")
        coordinator = self._make_coordinator(hass, make_mock_entry())

        result = coordinator._cover_manager.is_heat_protection_active(datetime(2026, 7, 1, 14, 0, 0))

        assert result is None

    def test_returns_none_when_daily_schedule_not_configured(self):
        """Returns None when cover_open_time/daily_close_time haven't been computed."""
        hass = make_mock_hass()
        hass.states.get.side_effect = lambda eid: self._temp_state(35.0) if eid == "sensor.temp" else make_calendar_state(state="off")
        coordinator = HomeShiftCoordinator(hass, self._make_entry())  # open_time/close_time left None

        result = coordinator._cover_manager.is_heat_protection_active(datetime(2026, 7, 1, 14, 0, 0))

        assert result is None

    def test_returns_none_when_sensor_unavailable(self):
        """Returns None when the temperature sensor is not found in HA state."""
        hass = make_mock_hass()
        hass.states.get.return_value = None
        coordinator = self._make_coordinator(hass, self._make_entry())

        result = coordinator._cover_manager.is_heat_protection_active(datetime(2026, 7, 1, 14, 0, 0))

        assert result is None

    def test_returns_none_when_sensor_has_invalid_state(self):
        """Returns None when temperature sensor state is not a number."""
        hass = make_mock_hass()
        bad_state = MagicMock()
        bad_state.state = "unavailable"
        hass.states.get.side_effect = lambda eid: bad_state if eid == "sensor.temp" else make_calendar_state(state="off")
        coordinator = self._make_coordinator(hass, self._make_entry())

        result = coordinator._cover_manager.is_heat_protection_active(datetime(2026, 7, 1, 14, 0, 0))

        assert result is None

    def test_exactly_at_threshold_returns_false(self):
        """Returns False when temperature == threshold (not strictly above)."""
        hass = make_mock_hass()
        hass.states.get.side_effect = lambda eid: self._temp_state(30.0) if eid == "sensor.temp" else make_calendar_state(state="off")
        coordinator = self._make_coordinator(hass, self._make_entry(threshold=30.0))

        result = coordinator._cover_manager.is_heat_protection_active(datetime(2026, 7, 1, 14, 0, 0))

        assert result is False


# ---------------------------------------------------------------------------
# Daily cover schedule — compute (open/close time)
# ---------------------------------------------------------------------------

def _no_rising_elevation():
    """Patch the rising-sun elevation lookup out; the setting one stays real.

    For the tests that read sunrise from a mocked sun.sun: with the lookup
    answering None, the opening falls back to plain sunrise, as on a day the
    sun never reaches the morning elevation.
    """
    from custom_components.homeshift import cover_manager

    real = cover_manager.sun_time_at_elevation
    return patch.object(
        cover_manager,
        "sun_time_at_elevation",
        side_effect=lambda hass, elevation, on_date, *, rising=False: (
            None if rising else real(hass, elevation, on_date)
        ),
    )


class TestDailyCoverScheduleCompute:
    """Verify async_compute_daily_schedule() sets cover_open_time / daily_close_time."""

    def _make_entry(self, entities=None, open_time_map="", earliest="07:10:00", elevation=-2.0):
        from custom_components.homeshift.const import (
            CONF_DAILY_COVER_ITEMS,
            CONF_DAILY_COVER_OPEN_TIME_MAP,
            CONF_SUNRISE_EARLIEST,
            CONF_DAILY_COVER_CLOSE_ELEVATION,
        )
        entry = make_mock_entry()
        entry.options = {
            CONF_DAILY_COVER_ITEMS: _cover_items(*(entities if entities is not None else ["cover.volets"])),
            CONF_DAILY_COVER_OPEN_TIME_MAP: open_time_map,
            CONF_SUNRISE_EARLIEST: earliest,
            CONF_DAILY_COVER_CLOSE_ELEVATION: elevation,
        }
        return entry

    def _sun_state(self, next_rising_iso: str | None = None, next_setting_iso: str | None = None):
        state = MagicMock()
        state.attributes = {}
        if next_rising_iso is not None:
            state.attributes["next_rising"] = next_rising_iso
        if next_setting_iso is not None:
            state.attributes["next_setting"] = next_setting_iso
        return state

    async def _run_compute(self, hass, entry, now, day_mode_key):
        """Compute the schedule, sunrise read from the mocked sun.sun (the location fallback)."""
        coordinator = HomeShiftCoordinator(hass, entry)
        with (
            patch("custom_components.homeshift.cover_manager.dt_util") as mock_dt,
            patch("custom_components.homeshift.cover_manager.sunrise_time", return_value=None),
            _no_rising_elevation(),
        ):
            from datetime import timezone, timedelta as tdelta
            tz_paris = timezone(tdelta(hours=2))
            mock_dt.as_local.side_effect = lambda dt: dt.astimezone(tz_paris)
            await coordinator._cover_manager.async_compute_daily_schedule(now, day_mode_key)
        return coordinator

    async def test_fixed_open_time_for_mode_with_custom_time(self):
        """Uses the mode's custom HH:MM value from the open-time map."""
        hass = make_mock_hass()
        hass.states.get.side_effect = lambda eid: self._sun_state(next_setting_iso="2026-07-01T19:30:00+00:00") if eid == "sun.sun" else None
        entry = self._make_entry(open_time_map="work:sunrise, home:08:30")

        coordinator = await self._run_compute(hass, entry, datetime(2026, 7, 1, 0, 5, 0), day_mode_key="home")

        assert coordinator._cover_manager.cover_open_time == "08:30"

    async def test_mode_missing_from_map_falls_back_to_default(self):
        """A day mode absent from the map falls back to DEFAULT_DAILY_COVER_OPEN_TIME (matches 'home' behavior)."""
        hass = make_mock_hass()
        hass.states.get.side_effect = lambda eid: self._sun_state(next_setting_iso="2026-07-01T19:30:00+00:00") if eid == "sun.sun" else None
        entry = self._make_entry(open_time_map="work:sunrise")

        coordinator = await self._run_compute(hass, entry, datetime(2026, 7, 1, 0, 5, 0), day_mode_key="away")

        assert coordinator._cover_manager.cover_open_time == "08:30"

    async def test_sunrise_based_open_time_when_mode_set_to_sunrise(self):
        """Uses sunrise (floored at earliest) when the mode's map value is 'sunrise'."""
        hass = make_mock_hass()
        # sunrise at 07:45 local (05:45 UTC + 2h)
        hass.states.get.side_effect = lambda eid: self._sun_state(next_rising_iso="2026-07-01T05:45:00+00:00") if eid == "sun.sun" else None
        entry = self._make_entry(open_time_map="work:sunrise", earliest="07:10:00")

        coordinator = await self._run_compute(hass, entry, datetime(2026, 7, 1, 0, 5, 0), day_mode_key="work")

        assert coordinator._cover_manager.cover_open_time == "07:45"

    async def test_sunrise_floored_at_earliest_when_sunrise_too_early(self):
        """Uses earliest when sunrise is before it (winter case)."""
        hass = make_mock_hass()
        # sunrise at 05:30 local (03:30 UTC + 2h) — earlier than the 07:10 floor
        hass.states.get.side_effect = lambda eid: self._sun_state(next_rising_iso="2026-07-01T03:30:00+00:00") if eid == "sun.sun" else None
        entry = self._make_entry(open_time_map="work:sunrise", earliest="07:10:00")

        coordinator = await self._run_compute(hass, entry, datetime(2026, 7, 1, 0, 5, 0), day_mode_key="work")

        assert coordinator._cover_manager.cover_open_time == "07:10"

    async def test_skip_value_sets_open_time_to_none(self):
        """A mode set to 'skip' results in cover_open_time = None (no automatic opening)."""
        hass = make_mock_hass()
        hass.states.get.side_effect = lambda eid: self._sun_state(next_setting_iso="2026-07-01T19:30:00+00:00") if eid == "sun.sun" else None
        entry = self._make_entry(open_time_map="away:skip, home:08:30")

        coordinator = await self._run_compute(hass, entry, datetime(2026, 7, 1, 0, 5, 0), day_mode_key="away")

        assert coordinator._cover_manager.cover_open_time is None

    async def test_noop_when_no_daily_cover_entities_configured(self):
        """Does nothing when no cover is configured."""
        hass = make_mock_hass()
        hass.states.get.side_effect = lambda eid: self._sun_state(next_setting_iso="2026-07-01T19:30:00+00:00") if eid == "sun.sun" else None
        entry = self._make_entry(entities=[])

        coordinator = await self._run_compute(hass, entry, datetime(2026, 7, 1, 0, 5, 0), day_mode_key="home")

        assert coordinator._cover_manager.cover_open_time is None
        assert coordinator._cover_manager.daily_close_time is None


class TestHeatProtectionOnSkipDays:
    """'skip' suppresses the opening only, never heat protection (audit B3)."""

    _make_entry = TestDailyCoverScheduleCompute._make_entry
    _sun_state = TestDailyCoverScheduleCompute._sun_state
    _run_compute = TestDailyCoverScheduleCompute._run_compute

    def _heat_entry(self, open_time_map="away:skip"):
        from custom_components.homeshift.const import (
            CONF_COVER_ENTITIES,
            CONF_COVER_TEMP_SENSOR,
            CONF_COVER_TEMP_THRESHOLD,
        )
        entry = self._make_entry(open_time_map=open_time_map, earliest="07:10:00")
        entry.options.update(
            {
                CONF_COVER_ENTITIES: ["cover.volet_sud"],
                CONF_COVER_TEMP_SENSOR: "sensor.temp",
                CONF_COVER_TEMP_THRESHOLD: 30.0,
            }
        )
        return entry

    def _states(self, cover_state="open", next_rising="2026-07-01T05:45:00+00:00"):
        def _get(entity_id):
            if entity_id == "sun.sun":
                return self._sun_state(next_rising_iso=next_rising, next_setting_iso="2026-07-01T19:30:00+00:00")
            if entity_id == "sensor.temp":
                state = MagicMock()
                state.state = "35.0"
                return state
            if entity_id == "cover.volet_sud":
                state = MagicMock()
                state.state = cover_state
                return state
            return None

        return _get

    async def test_the_window_starts_at_sunrise_on_a_skip_day(self):
        hass = make_mock_hass()
        hass.states.get.side_effect = self._states()

        coordinator = await self._run_compute(hass, self._heat_entry(), datetime(2026, 7, 1, 0, 5, 0), day_mode_key="away")

        manager = coordinator._cover_manager
        assert manager.cover_open_time is None
        assert manager.heat_window_start == "07:45"

    async def test_the_window_starts_at_the_earliest_time_when_sunrise_is_unknown(self):
        hass = make_mock_hass()
        hass.states.get.side_effect = self._states(next_rising=None)

        coordinator = await self._run_compute(hass, self._heat_entry(), datetime(2026, 7, 1, 0, 5, 0), day_mode_key="away")

        assert coordinator._cover_manager.heat_window_start == "07:10"

    async def test_an_opening_day_keeps_the_opening_time_as_window_start(self):
        hass = make_mock_hass()
        hass.states.get.side_effect = self._states()

        coordinator = await self._run_compute(
            hass, self._heat_entry(open_time_map="home:09:15"), datetime(2026, 7, 1, 0, 5, 0), day_mode_key="home"
        )

        assert coordinator._cover_manager.heat_window_start == "09:15"

    async def test_a_hot_skip_day_still_closes_the_cover(self):
        """Away with 'skip' during a heatwave: the south cover must still close."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.side_effect = self._states()
        coordinator = await self._run_compute(hass, self._heat_entry(), datetime(2026, 7, 1, 0, 5, 0), day_mode_key="away")

        await coordinator._cover_manager.async_check_heat_protection(datetime(2026, 7, 1, 14, 0, 0))

        hass.services.async_call.assert_awaited_once()
        assert hass.services.async_call.call_args.args[:2] == ("cover", "close_cover")

    async def test_a_cover_already_closed_receives_nothing(self):
        """No stop or My press on a cover still down from last night."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.side_effect = self._states(cover_state="closed")
        coordinator = await self._run_compute(hass, self._heat_entry(), datetime(2026, 7, 1, 0, 5, 0), day_mode_key="away")

        await coordinator._cover_manager.async_check_heat_protection(datetime(2026, 7, 1, 14, 0, 0))

        hass.services.async_call.assert_not_called()

    async def test_the_window_start_gets_a_timer_on_a_skip_day(self):
        hass = make_mock_hass()
        hass.states.get.side_effect = self._states()
        coordinator = await self._run_compute(hass, self._heat_entry(), datetime(2026, 7, 1, 0, 5, 0), day_mode_key="away")

        with (
            patch("custom_components.homeshift.coordinator.dt_util") as mock_dt,
            patch(
                "custom_components.homeshift.coordinator.async_track_point_in_time",
                return_value=MagicMock(),
            ) as mock_track,
        ):
            mock_dt.now.return_value = datetime(2026, 7, 1, 0, 5, 0)
            coordinator._schedule_cover_timers()

        fire_times = [call.args[2] for call in mock_track.call_args_list]
        assert datetime(2026, 7, 1, 7, 45, 0) in fire_times


class TestDailyCoverScheduleUsesTodaysDayMode:
    """Regression: a midnight day-mode change must be applied BEFORE the daily
    cover schedule is computed for the new day, not after.

    coordinator._async_update_data() detects a new day and resolves today's
    day mode in the same call. async_compute_daily_schedule() must run with
    the newly-resolved mode (e.g. Sunday 'Home' -> Monday 'Work'), not the
    stale mode from before the midnight transition — otherwise the open time
    for the whole day is computed using yesterday's mode.
    """

    async def test_midnight_mode_change_uses_new_mode_for_open_time(self):
        from custom_components.homeshift.const import (
            CONF_DAILY_COVER_ITEMS,
            CONF_DAILY_COVER_OPEN_TIME_MAP,
        )

        hass = make_mock_hass()
        entry = make_mock_entry()
        entry.options = {
            CONF_DAILY_COVER_ITEMS: _cover_items("cover.volets"),
            CONF_DAILY_COVER_OPEN_TIME_MAP: "home:08:30, work:07:10",
        }

        sun_state = MagicMock()
        sun_state.attributes = {"next_setting": "2026-07-20T19:30:00+00:00"}

        def _states_get(entity_id):
            if entity_id == "sun.sun":
                return sun_state
            return make_calendar_state(state="off")

        hass.states.get.side_effect = _states_get

        coordinator = HomeShiftCoordinator(hass, entry)
        set_day_mode(coordinator, "Maison")  # Sunday's mode (weekend)
        coordinator._today_date = date(2026, 7, 19)  # Sunday

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt, \
             patch("custom_components.homeshift.cover_manager.dt_util") as mock_cover_dt:
            monday = datetime(2026, 7, 20, 0, 5, 0)  # Monday, just after midnight
            mock_dt.now.return_value = monday
            from datetime import timezone, timedelta as tdelta
            tz_paris = timezone(tdelta(hours=2))
            mock_cover_dt.as_local.side_effect = lambda dt: dt.astimezone(tz_paris)
            await coordinator.async_update_data()

        # Monday is a weekday with no calendar event -> resolves to the default mode
        assert coordinator.day_mode == "Travail"
        # ... and the daily schedule must use THAT mode's open time (07:10),
        # not the stale Sunday/Home value (08:30).
        assert coordinator._cover_manager.cover_open_time == "07:10"


class TestCoverScheduleFollowsLateModeChange:
    """Regression: on Saturday 2026-10-10 the covers opened at the Friday
    'Remote' time. At 00:00:00 the calendar entity still reported Friday's
    all-day 'Télétravail' event (its state updates on its own schedule), the
    schedule was computed with 'remote', and the switch to 'Maison' at the
    next poll did not move the opening time.
    """

    OPEN_TIME_MAP = "home:08:30, work:07:10, remote:07:44"

    def _coordinator(self, calendar_states: list):
        from custom_components.homeshift.const import (
            CONF_DAILY_COVER_ITEMS,
            CONF_DAILY_COVER_OPEN_TIME_MAP,
        )

        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        entry = make_mock_entry()
        entry.options = {
            CONF_DAILY_COVER_ITEMS: _cover_items("cover.volets"),
            CONF_DAILY_COVER_OPEN_TIME_MAP: self.OPEN_TIME_MAP,
        }
        sun_state = MagicMock()
        sun_state.attributes = {"next_setting": "2026-10-10T17:08:00+00:00"}
        current = {"calendar": calendar_states[0]}

        def _states_get(entity_id):
            if entity_id == "sun.sun":
                return sun_state
            if entity_id == "calendar.teletravail":
                return current["calendar"]
            return make_calendar_state(state="off")

        hass.states.get.side_effect = _states_get
        coordinator = HomeShiftCoordinator(hass, entry)
        coordinator._cover_manager._store = MagicMock()
        coordinator._cover_manager._store.async_save = AsyncMock()
        return coordinator, current

    async def _update_at(self, coordinator, at: datetime) -> None:
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt, \
             patch("custom_components.homeshift.cover_manager.dt_util") as mock_cover_dt:
            from datetime import timedelta as tdelta, timezone

            mock_dt.now.return_value = at
            mock_cover_dt.now.return_value = at
            mock_cover_dt.as_local.side_effect = lambda dt: dt.astimezone(timezone(tdelta(hours=2)))
            await coordinator.async_update_data()

    async def test_event_that_just_ended_does_not_set_the_new_day_mode(self):
        friday_event = make_calendar_state(
            state="on",
            message="Télétravail",
            start_time="2026-10-09 00:00:00",
            end_time="2026-10-10 00:00:00",
        )
        coordinator, _ = self._coordinator([friday_event])
        set_day_mode(coordinator, "Télétravail")
        coordinator._today_date = date(2026, 10, 9)
        coordinator._schedule_next_mode_timer = MagicMock()
        coordinator._schedule_cover_timers = MagicMock()

        await self._update_at(coordinator, datetime(2026, 10, 10, 0, 0, 0))

        assert coordinator.day_mode == "Maison"
        assert coordinator._cover_manager.cover_open_time == "08:30"

    async def test_mode_change_after_midnight_moves_the_open_time(self):
        # Monday: at midnight the remote event is not visible yet.
        coordinator, current = self._coordinator([make_calendar_state(state="off")])
        set_day_mode(coordinator, "Maison")
        coordinator._today_date = date(2026, 10, 11)
        coordinator._schedule_next_mode_timer = MagicMock()
        coordinator._schedule_cover_timers = MagicMock()

        await self._update_at(coordinator, datetime(2026, 10, 12, 0, 0, 0))
        assert coordinator._cover_manager.cover_open_time == "07:10"

        current["calendar"] = make_calendar_state(
            state="on",
            message="Télétravail",
            start_time="2026-10-12 00:00:00",
            end_time="2026-10-13 00:00:00",
        )
        await self._update_at(coordinator, datetime(2026, 10, 12, 0, 5, 0))

        assert coordinator.day_mode == "Télétravail"
        assert coordinator._cover_manager.cover_open_time == "07:44"
        coordinator._schedule_cover_timers.assert_called()

    async def test_open_time_kept_once_the_covers_opened(self):
        coordinator, current = self._coordinator([make_calendar_state(state="off")])
        set_day_mode(coordinator, "Travail")
        coordinator._today_date = date(2026, 10, 11)
        coordinator._schedule_next_mode_timer = MagicMock()
        coordinator._schedule_cover_timers = MagicMock()
        await self._update_at(coordinator, datetime(2026, 10, 12, 0, 0, 0))
        await self._update_at(coordinator, datetime(2026, 10, 12, 7, 10, 0))
        assert coordinator._cover_manager.opened_on(date(2026, 10, 12))

        current["calendar"] = make_calendar_state(
            state="on",
            message="Télétravail",
            start_time="2026-10-12 13:00:00",
            end_time="2026-10-12 18:00:00",
        )
        await self._update_at(coordinator, datetime(2026, 10, 12, 13, 0, 0))

        assert coordinator.day_mode == "Télétravail"
        assert coordinator._cover_manager.cover_open_time == "07:10"

    async def test_manual_change_before_the_open_moves_the_open_time(self):
        coordinator, _ = self._coordinator([make_calendar_state(state="off")])
        set_day_mode(coordinator, "Travail")
        coordinator._today_date = date(2026, 10, 11)
        coordinator._schedule_next_mode_timer = MagicMock()
        coordinator._schedule_cover_timers = MagicMock()
        coordinator.async_refresh_schedulers = AsyncMock()
        coordinator._async_save_state = AsyncMock()
        coordinator.async_set_updated_data = MagicMock()
        await self._update_at(coordinator, datetime(2026, 10, 12, 0, 0, 0))

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 10, 12, 6, 30, 0)
            await coordinator.async_set_day_mode("Maison")

        assert coordinator._cover_manager.cover_open_time == "08:30"


# ---------------------------------------------------------------------------
# Daily cover schedule — check (open/close actions)
# ---------------------------------------------------------------------------

class TestDailyCoverScheduleCheck:
    """Verify async_check_daily_schedule() opens/closes covers at the computed times."""

    def _make_entry(self, entities=None):
        from custom_components.homeshift.const import CONF_DAILY_COVER_ITEMS
        entry = make_mock_entry()
        entry.options = {
            CONF_DAILY_COVER_ITEMS: _cover_items(*(entities if entities is not None else ["cover.volets"])),
        }
        return entry

    def _make_coordinator(self, hass, entry, open_time=None, close_time=None):
        coordinator = HomeShiftCoordinator(hass, entry)
        coordinator._cover_manager.cover_open_time = open_time
        coordinator._cover_manager.daily_close_time = close_time
        return coordinator

    async def test_opens_covers_at_open_time(self):
        """cover.open_cover is called once now.time() reaches the computed open time."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.return_value = make_calendar_state(state="off")
        entry = self._make_entry()
        coordinator = self._make_coordinator(hass, entry, open_time="08:30", close_time="21:40")

        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 30, 0))

        hass.services.async_call.assert_called_once()
        call = hass.services.async_call.call_args
        assert call.args[0] == "cover"
        assert call.args[1] == "open_cover"
        assert "cover.volets" in call.args[2]["entity_id"]

    async def test_closes_covers_at_close_time(self):
        """cover.close_cover is called once now.time() reaches the computed close time."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.return_value = make_calendar_state(state="off")
        entry = self._make_entry()
        coordinator = self._make_coordinator(hass, entry, open_time="08:30", close_time="21:40")
        # Already opened today, so only the close action is under test here.
        coordinator._cover_manager._daily_opened_date = date(2026, 7, 1)

        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 40, 0))

        hass.services.async_call.assert_called_once()
        call = hass.services.async_call.call_args
        assert call.args[0] == "cover"
        assert call.args[1] == "close_cover"
        assert "cover.volets" in call.args[2]["entity_id"]

    async def test_no_action_before_open_time(self):
        """No call yet when now is before the computed open time."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.return_value = make_calendar_state(state="off")
        entry = self._make_entry()
        coordinator = self._make_coordinator(hass, entry, open_time="08:30", close_time="21:40")

        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 7, 0, 0))

        hass.services.async_call.assert_not_called()

    async def test_no_open_call_but_close_still_fires_when_open_time_is_none(self):
        """cover_open_time=None (mode resolved to 'skip') skips the open, but close is unconditional."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.return_value = make_calendar_state(state="off")
        entry = self._make_entry()
        coordinator = self._make_coordinator(hass, entry, open_time=None, close_time="21:40")

        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 40, 0))

        hass.services.async_call.assert_called_once()
        call = hass.services.async_call.call_args
        assert call.args[1] == "close_cover"

    async def test_noop_when_no_daily_cover_entities_configured(self):
        """No call when no cover is configured."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.return_value = make_calendar_state(state="off")
        entry = self._make_entry(entities=[])
        coordinator = self._make_coordinator(hass, entry, open_time="08:30", close_time="21:40")

        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 40, 0))

        hass.services.async_call.assert_not_called()

    async def test_open_and_close_each_fire_once_per_day(self):
        """A second check later the same day does not repeat either action."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.return_value = make_calendar_state(state="off")
        entry = self._make_entry()
        coordinator = self._make_coordinator(hass, entry, open_time="08:30", close_time="21:40")

        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 30, 0))
        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 12, 0, 0))
        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 40, 0))
        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 22, 0, 0))

        assert hass.services.async_call.call_count == 2  # one open + one close, not repeated

    async def test_a_missed_open_is_not_caught_up_after_the_close_time(self):
        """Back after the close time with no open today: close only, never open-then-close."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.return_value = make_calendar_state(state="off")
        entry = self._make_entry()
        coordinator = self._make_coordinator(hass, entry, open_time="08:30", close_time="21:40")

        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 22, 15, 0))

        services = [call.args[1] for call in hass.services.async_call.call_args_list]
        assert services == ["close_cover"]

    async def test_a_missed_open_is_caught_up_before_the_close_time(self):
        """Back in the afternoon: the missed open still runs."""
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.return_value = make_calendar_state(state="off")
        entry = self._make_entry()
        coordinator = self._make_coordinator(hass, entry, open_time="08:30", close_time="21:40")

        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 15, 0, 0))

        services = [call.args[1] for call in hass.services.async_call.call_args_list]
        assert services == ["open_cover"]


# ---------------------------------------------------------------------------
# Next-mode timer scheduling
# ---------------------------------------------------------------------------

class TestServiceFailuresAreContained:
    """A failing cover/button/switch service is logged, never raised (audit P1, P3)."""

    def _entry(self, **options):
        from custom_components.homeshift.const import CONF_DAILY_COVER_ITEMS

        entry = make_mock_entry()
        entry.options = {CONF_DAILY_COVER_ITEMS: _cover_items("cover.volets"), **options}
        return entry

    def _hass(self, fail_on: set[tuple[str, str]], error: Exception | None = None):
        from homeassistant.exceptions import HomeAssistantError

        hass = make_mock_hass()
        hass.states.get.return_value = make_calendar_state(state="off")

        async def _call(domain, service, data=None, **kwargs):
            if (domain, service) in fail_on:
                raise error or HomeAssistantError("Somfy API timeout")
            if (domain, service) == ("weather", "get_forecasts"):
                return {data["entity_id"]: {"forecast": [{"temperature": 35.0}]}}
            return None

        hass.services.async_call = AsyncMock(side_effect=_call)
        return hass

    async def test_a_failed_open_is_logged_and_retried(self, caplog):
        hass = self._hass({("cover", "open_cover")})
        coordinator = HomeShiftCoordinator(hass, self._entry())
        manager = coordinator._cover_manager
        manager.cover_open_time = "08:30"

        with caplog.at_level("WARNING"):
            await manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 30, 0))
        assert manager.missed_opens == ["cover.volets"]
        assert not manager.opened_on(date(2026, 7, 1))
        assert "open_cover failed" in caplog.text

        hass.services.async_call.side_effect = None
        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 35, 0))
        assert manager.missed_opens == []
        assert manager.opened_on(date(2026, 7, 1))

    async def test_a_refused_service_payload_is_contained_too(self, caplog):
        """A service schema error (vol.Invalid) is logged like any failure, not raised."""
        import voluptuous as vol

        hass = self._hass({("cover", "close_cover")}, vol.Invalid("not a cover"))
        coordinator = HomeShiftCoordinator(hass, self._entry())
        manager = coordinator._cover_manager
        manager.daily_close_time = "21:30"

        with caplog.at_level("WARNING"):
            await manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 30, 0))

        assert manager.missed_closes == ["cover.volets"]
        assert "close_cover failed" in caplog.text

    async def test_a_failed_close_is_not_marked_done(self):
        hass = self._hass({("cover", "close_cover")})
        coordinator = HomeShiftCoordinator(hass, self._entry())
        manager = coordinator._cover_manager
        manager.daily_close_time = "21:30"

        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 30, 0))

        assert manager.missed_closes == ["cover.volets"]

    async def test_a_failed_reactive_close_leaves_the_cover_unprotected_for_a_retry(self):
        from custom_components.homeshift.const import CONF_COVER_ENTITIES, CONF_COVER_TEMP_SENSOR

        hass = self._hass({("cover", "close_cover")})
        temp = MagicMock()
        temp.state = "35.0"
        hass.states.get.side_effect = lambda e: temp if e == "sensor.temp" else make_calendar_state(state="off")
        coordinator = HomeShiftCoordinator(
            hass, self._entry(**{CONF_COVER_ENTITIES: ["cover.sud"], CONF_COVER_TEMP_SENSOR: "sensor.temp"})
        )
        manager = coordinator._cover_manager
        manager.cover_open_time, manager.daily_close_time = "08:00", "21:00"

        await manager.async_check_heat_protection(datetime(2026, 7, 1, 14, 0, 0))

        assert manager._heat_closed is False

    async def test_a_failed_proactive_close_is_retried_the_same_day(self):
        from custom_components.homeshift.const import (
            CONF_COVER_ENTITIES,
            CONF_COVER_TEMP_SENSOR,
            CONF_COVER_TEMP_THRESHOLD,
            CONF_COVER_WEATHER_ENTITY,
        )

        hass = self._hass({("cover", "close_cover")})
        coordinator = HomeShiftCoordinator(
            hass,
            self._entry(
                **{
                    CONF_COVER_ENTITIES: ["cover.sud"],
                    CONF_COVER_TEMP_SENSOR: "sensor.temp",
                    CONF_COVER_TEMP_THRESHOLD: 99.0,
                    CONF_COVER_WEATHER_ENTITY: "weather.home",
                }
            ),
        )
        manager = coordinator._cover_manager
        manager.cover_open_time, manager.daily_close_time = "08:00", "21:00"

        await manager.async_check_heat_protection(datetime(2026, 7, 1, 8, 0, 0))

        assert manager._proactive_checked_date is None
        assert manager._heat_closed is False

    async def test_the_coordinator_update_survives_a_cover_failure(self):
        """The failure no longer turns every HomeShift entity unavailable."""
        hass = self._hass({("cover", "open_cover")})
        coordinator = HomeShiftCoordinator(hass, self._entry())
        coordinator._cover_manager.cover_open_time = "08:30"
        coordinator._cover_schedule_date = date(2026, 7, 1)

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 7, 1, 9, 0, 0)
            result = await coordinator.async_update_data()

        assert result["day_mode"] == coordinator.day_mode

    async def test_scheduler_switches_are_awaited_and_failures_logged(self, caplog):
        hass = self._hass({("switch", "turn_off")})
        coordinator = HomeShiftCoordinator(
            hass, make_mock_entry(schedulers_per_mode={"home": ["switch.a"], "work": ["switch.b"]})
        )
        coordinator._day_mode = "Travail"

        with caplog.at_level("WARNING"):
            await coordinator.async_refresh_schedulers()

        assert "switch.turn_off failed" in caplog.text
        turn_on = [c for c in hass.services.async_call.call_args_list if c.args[1] == "turn_on"]
        assert turn_on and turn_on[0].kwargs["blocking"] is True

class TestARetryLeavesTheOtherCoversAlone:
    """While one cover fails, the retries only reach that cover."""

    def _setup(self, **options):
        from homeassistant.exceptions import HomeAssistantError

        from custom_components.homeshift.const import CONF_DAILY_COVER_ITEMS

        hass = make_mock_hass()
        states: dict = {}
        hass.states.get.side_effect = states_get(states)
        failing = {"cover.panne"}

        async def _call(_domain, _service, data=None, **_kwargs):
            if data["entity_id"] in [[cover] for cover in failing]:
                raise HomeAssistantError("the motor does not answer")

        hass.services.async_call = AsyncMock(side_effect=_call)
        entry = make_mock_entry()
        entry.options = {CONF_DAILY_COVER_ITEMS: _cover_items("cover.salon", "cover.panne"), **options}
        manager = HomeShiftCoordinator(hass, entry)._cover_manager
        manager._async_save_state = AsyncMock()
        manager.cover_open_time, manager.daily_close_time = "08:30", "21:40"
        return hass, manager, failing, states

    def _sent(self, hass):
        sent = [(call.args[1], call.args[2]["entity_id"]) for call in hass.services.async_call.call_args_list]
        hass.services.async_call.reset_mock()
        return sent

    async def test_the_open_is_retried_for_the_failed_cover_only(self):
        hass, manager, failing, _states = self._setup()

        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 30))
        assert self._sent(hass) == [("open_cover", ["cover.salon"]), ("open_cover", ["cover.panne"])]
        # The day started for the covers: a later mode change leaves the open time alone.
        assert manager.opened_on(date(2026, 7, 1))

        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 35))
        assert self._sent(hass) == [("open_cover", ["cover.panne"])]

        failing.clear()
        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 40))
        assert self._sent(hass) == [("open_cover", ["cover.panne"])]
        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 45))
        assert self._sent(hass) == []

    async def test_the_close_is_retried_for_the_failed_cover_only(self):
        """A cover reopened by hand in the evening stays open."""
        hass, manager, _failing, _states = self._setup()
        manager._daily_opened_date = date(2026, 7, 1)

        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 40))
        assert self._sent(hass) == [("close_cover", ["cover.salon"]), ("close_cover", ["cover.panne"])]
        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 45))
        assert self._sent(hass) == [("close_cover", ["cover.panne"])]

    async def test_a_my_button_is_not_pressed_again(self):
        from custom_components.homeshift.const import CONF_DAILY_COVER_ITEMS

        items = _cover_items("cover.panne") + [
            {"cover": "cover.salon", "window_sensor": "", "my_button": "button.salon_my"}
        ]
        hass, manager, _failing, _states = self._setup(**{CONF_DAILY_COVER_ITEMS: items})
        manager._daily_opened_date = date(2026, 7, 1)

        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 40))
        assert ("press", "button.salon_my") in self._sent(hass)
        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 45))
        assert self._sent(hass) == [("close_cover", ["cover.panne"])]

    async def test_a_cover_behind_an_open_window_is_reported_despite_the_failure(self):
        from custom_components.homeshift.const import CONF_DAILY_COVER_ITEMS

        items = _cover_items("cover.panne") + [
            {"cover": "cover.salon", "window_sensor": "binary_sensor.salon", "my_button": ""}
        ]
        _hass, manager, _failing, states = self._setup(**{CONF_DAILY_COVER_ITEMS: items})
        states["binary_sensor.salon"] = MagicMock(state="on")
        manager._daily_opened_date = date(2026, 7, 1)

        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 40))
        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 45))

        assert manager.covers_left_open == {"cover.salon": "binary_sensor.salon", "cover.panne": ""}

    async def test_a_cover_closed_against_the_heat_is_not_reopened_by_a_retry(self):
        from custom_components.homeshift.const import CONF_COVER_ENTITIES

        hass, manager, failing, _states = self._setup(**{CONF_COVER_ENTITIES: ["cover.panne"]})
        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 30))
        self._sent(hass)
        manager._heat_closed = True
        failing.clear()

        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 35))

        assert self._sent(hass) == []

    async def test_the_next_day_starts_afresh(self):
        hass, manager, _failing, _states = self._setup()
        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 30))
        self._sent(hass)

        await manager.async_check_daily_schedule(datetime(2026, 7, 2, 8, 30))

        assert self._sent(hass) == [("open_cover", ["cover.salon"]), ("open_cover", ["cover.panne"])]

    async def test_a_restart_keeps_the_covers_already_reached(self):
        hass, manager, _failing, _states = self._setup()
        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 30))
        self._sent(hass)
        manager._store.async_save = AsyncMock()
        await type(manager)._async_save_state(manager)
        saved = manager._store.async_save.await_args.args[0]

        _hass, restarted, _failing, _states = self._setup()
        restarted._hass = hass
        restarted._store.async_load = AsyncMock(return_value=saved)
        await restarted.async_restore_state()
        await restarted.async_check_daily_schedule(datetime(2026, 7, 1, 8, 35))

        assert self._sent(hass) == [("open_cover", ["cover.panne"])]

class TestAnUnavailableCoverIsCaughtUp:
    """A cover unavailable at the scheduled time moves once it answers."""

    KITCHEN = "cover.cuisine"

    def _setup(self, items=None, **options):
        from custom_components.homeshift.const import CONF_DAILY_COVER_ITEMS

        hass = make_mock_hass()
        states: dict = {self.KITCHEN: MagicMock(state="unavailable")}
        hass.states.get.side_effect = states_get(states)
        hass.services.async_call = AsyncMock()
        entry = make_mock_entry()
        entry.options = {
            CONF_DAILY_COVER_ITEMS: items or _cover_items("cover.salon", self.KITCHEN),
            **options,
        }
        manager = HomeShiftCoordinator(hass, entry)._cover_manager
        manager._async_save_state = AsyncMock()
        manager.cover_open_time, manager.daily_close_time = "08:30", "21:40"
        return manager, states

    async def _check(self, manager, *when):
        """Run the schedule at `when` (day, hour, minute of July 2026) and return the commands sent."""
        call = manager._hass.services.async_call
        call.reset_mock()
        await manager.async_check_daily_schedule(datetime(2026, 7, *when))
        sent = [(c.args[1], c.args[2]["entity_id"]) for c in call.call_args_list]
        return [(service, target[0] if isinstance(target, list) else target) for service, target in sent]

    async def test_the_morning_open(self, caplog):
        manager, states = self._setup()

        assert await self._check(manager, 1, 8, 30) == [("open_cover", "cover.salon")]
        assert await self._check(manager, 1, 8, 35) == []
        assert caplog.text.count("could not be opened: ['cover.cuisine']") == 1

        states[self.KITCHEN] = MagicMock(state="closed")
        assert await self._check(manager, 1, 10, 0) == [("open_cover", self.KITCHEN)]
        assert await self._check(manager, 1, 10, 5) == []

    async def test_a_morning_open_is_dropped_at_the_evening_close(self):
        manager, states = self._setup()
        await self._check(manager, 1, 8, 30)

        assert await self._check(manager, 1, 21, 40) == [("close_cover", "cover.salon")]
        states[self.KITCHEN] = MagicMock(state="open")

        assert await self._check(manager, 1, 22, 0) == [("close_cover", self.KITCHEN)]

    async def test_the_evening_close_is_caught_up_after_midnight(self):
        manager, states = self._setup()
        manager._daily_opened_date = date(2026, 7, 1)
        assert await self._check(manager, 1, 21, 40) == [("close_cover", "cover.salon")]
        assert manager.covers_left_open == {self.KITCHEN: ""}

        states[self.KITCHEN] = MagicMock(state="open")
        assert await self._check(manager, 2, 1, 0) == [("close_cover", self.KITCHEN)]
        assert manager.covers_left_open == {}

    async def test_the_evening_close_is_dropped_at_the_next_morning_open(self):
        manager, states = self._setup()
        manager._daily_opened_date = date(2026, 7, 1)
        await self._check(manager, 1, 21, 40)

        states[self.KITCHEN] = MagicMock(state="open")
        assert await self._check(manager, 2, 8, 30) == [
            ("open_cover", "cover.salon"),
            ("open_cover", self.KITCHEN),
        ]
        assert manager.missed_closes == []

    async def test_the_evening_close_is_never_caught_up_in_the_daytime(self):
        """Not even on a day the covers do not open."""
        manager, states = self._setup()
        manager._daily_opened_date = date(2026, 7, 1)
        await self._check(manager, 1, 21, 40)
        manager.cover_open_time, manager._heat_window_fallback = None, "07:00"

        states[self.KITCHEN] = MagicMock(state="open")
        assert await self._check(manager, 2, 14, 0) == []

    async def test_a_cover_found_closed_gets_no_command(self):
        manager, states = self._setup()
        manager._daily_opened_date = date(2026, 7, 1)
        await self._check(manager, 1, 21, 40)

        states[self.KITCHEN] = MagicMock(state="closed")
        assert await self._check(manager, 1, 22, 0) == []
        assert manager.covers_left_open == {}
        assert manager.missed_closes == []

    async def test_a_paused_cover_is_not_caught_up(self):
        manager, states = self._setup()
        await self._check(manager, 1, 8, 30)
        manager._inhibited = {self.KITCHEN: None}
        states[self.KITCHEN] = MagicMock(state="closed")
        assert await self._check(manager, 1, 9, 0) == []

        manager._inhibited = {}  # nor once the pause ends
        assert await self._check(manager, 1, 10, 0) == []

    async def test_a_cover_closed_against_the_heat_is_not_opened(self):
        from custom_components.homeshift.const import CONF_COVER_ENTITIES

        manager, states = self._setup(**{CONF_COVER_ENTITIES: [self.KITCHEN]})
        await self._check(manager, 1, 8, 30)
        manager._heat_closed = True

        states[self.KITCHEN] = MagicMock(state="closed")
        assert await self._check(manager, 1, 14, 0) == []

    async def test_an_open_window_still_keeps_it_up(self):
        from custom_components.homeshift.const import CONF_CLOSE_WHEN_WINDOW_SHUTS

        items = [{"cover": self.KITCHEN, "window_sensor": "binary_sensor.w", "my_button": ""}]
        manager, states = self._setup(items, **{CONF_CLOSE_WHEN_WINDOW_SHUTS: True})
        manager._daily_opened_date = date(2026, 7, 1)
        states["binary_sensor.w"] = MagicMock(state="off")
        await self._check(manager, 1, 21, 40)

        states[self.KITCHEN] = MagicMock(state="open")
        states["binary_sensor.w"] = MagicMock(state="on")
        assert await self._check(manager, 1, 22, 0) == []
        assert manager.covers_left_open == {self.KITCHEN: "binary_sensor.w"}

        states["binary_sensor.w"] = MagicMock(state="off")
        assert await self._check(manager, 1, 22, 30) == [("close_cover", self.KITCHEN)]

    async def test_a_window_shut_while_the_cover_is_unavailable_keeps_it_waiting(self):
        from custom_components.homeshift.const import CONF_CLOSE_WHEN_WINDOW_SHUTS

        items = [{"cover": self.KITCHEN, "window_sensor": "binary_sensor.w", "my_button": ""}]
        manager, states = self._setup(items, **{CONF_CLOSE_WHEN_WINDOW_SHUTS: True})
        manager._daily_opened_date = date(2026, 7, 1)
        states["binary_sensor.w"] = MagicMock(state="on")
        await self._check(manager, 1, 21, 40)

        states["binary_sensor.w"] = MagicMock(state="off")
        assert await self._check(manager, 1, 22, 0) == []
        states[self.KITCHEN] = MagicMock(state="open")
        assert await self._check(manager, 1, 22, 5) == [("close_cover", self.KITCHEN)]

    async def test_an_unavailable_my_button_is_pressed_later(self):
        items = [{"cover": "cover.salon", "window_sensor": "", "my_button": "button.my"}]
        manager, states = self._setup(items)
        manager._daily_opened_date = date(2026, 7, 1)
        states["button.my"] = MagicMock(state="unavailable")
        assert await self._check(manager, 1, 21, 40) == []

        states["button.my"] = MagicMock(state="unknown")
        assert await self._check(manager, 1, 21, 45) == [("press", "button.my")]
        assert await self._check(manager, 1, 21, 50) == []

    async def test_a_manual_action_the_other_way_drops_it(self):
        manager, states = self._setup()
        await self._check(manager, 1, 8, 30)
        await manager.async_close_covers_now()
        states[self.KITCHEN] = MagicMock(state="closed")
        assert await self._check(manager, 1, 9, 0) == []

        states[self.KITCHEN] = MagicMock(state="unavailable")
        await self._check(manager, 1, 21, 40)
        await manager.async_open_covers_now()
        states[self.KITCHEN] = MagicMock(state="open")
        assert await self._check(manager, 1, 22, 0) == []

    async def test_a_mode_change_still_moves_the_open_time_while_no_cover_opened(self):
        manager, _states = self._setup(_cover_items(self.KITCHEN))
        await self._check(manager, 1, 8, 30)

        assert not manager.opened_on(date(2026, 7, 1))

    async def test_a_restart_keeps_what_was_missed(self):
        manager, _states = self._setup()
        manager._daily_opened_date = date(2026, 7, 1)
        await self._check(manager, 1, 21, 40)
        manager._store.async_save = AsyncMock()
        await type(manager)._async_save_state(manager)
        saved = manager._store.async_save.await_args.args[0]

        restarted, states = self._setup()
        restarted._store.async_load = AsyncMock(return_value=saved)
        await restarted.async_restore_state()
        states[self.KITCHEN] = MagicMock(state="open")

        assert await self._check(restarted, 1, 22, 0) == [("close_cover", self.KITCHEN)]


class TestManualCoverActions:
    """The Open/Close covers buttons and services (feature: manual cover control)."""

    def _manager(self, items, states=None, fail_on=frozenset()):
        from homeassistant.exceptions import HomeAssistantError

        from custom_components.homeshift.const import CONF_DAILY_COVER_ITEMS

        entry = make_mock_entry()
        entry.options = {CONF_DAILY_COVER_ITEMS: items}
        hass = make_mock_hass()
        states = states or {}
        hass.states.get.side_effect = states_get(states)

        async def _call(domain, service, data=None, **kwargs):
            if (domain, service) in fail_on:
                raise HomeAssistantError("Somfy API timeout")

        hass.services.async_call = AsyncMock(side_effect=_call)
        coordinator = HomeShiftCoordinator(hass, entry)
        return hass, coordinator._cover_manager

    def _calls(self, hass):
        return [(c.args[0], c.args[1], c.args[2]["entity_id"]) for c in hass.services.async_call.call_args_list]

    async def test_open_opens_every_cover_whatever_the_time_or_skip(self):
        hass, manager = self._manager(_cover_items("cover.salon", "cover.chambre"))
        manager.cover_open_time = None  # a 'skip' day

        assert await manager.async_open_covers_now() is True

        assert self._calls(hass) == [("cover", "open_cover", ["cover.salon", "cover.chambre"])]

    async def test_close_follows_the_evening_close_rules(self):
        """Open window: left up. My button: pressed instead of close_cover."""
        window = MagicMock()
        window.state = "on"
        items = [
            {"cover": "cover.salon", "window_sensor": "", "my_button": ""},
            {"cover": "cover.cuisine", "window_sensor": "binary_sensor.fenetre_cuisine", "my_button": ""},
            {"cover": "cover.bureau", "window_sensor": "", "my_button": "button.bureau_my"},
        ]
        hass, manager = self._manager(items, states={"binary_sensor.fenetre_cuisine": window})

        assert await manager.async_close_covers_now() is True

        assert self._calls(hass) == [
            ("cover", "close_cover", ["cover.salon"]),
            ("button", "press", "button.bureau_my"),
        ]

    async def test_manual_actions_leave_the_daily_schedule_alone(self):
        """The scheduled open and close still run after a manual action."""
        hass, manager = self._manager(_cover_items("cover.salon"))
        manager.cover_open_time = "08:30"
        manager.daily_close_time = "21:30"

        await manager.async_close_covers_now()
        await manager.async_open_covers_now()
        assert manager._daily_opened_date is None
        assert manager._daily_closed_date is None
        assert manager.covers_left_open == {}

        hass.services.async_call.reset_mock()
        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 30, 0))
        assert ("cover", "open_cover", ["cover.salon"]) in self._calls(hass)

    async def test_a_failure_is_logged_not_raised(self, caplog):
        hass, manager = self._manager(_cover_items("cover.salon"), fail_on={("cover", "close_cover")})

        with caplog.at_level("WARNING"):
            assert await manager.async_close_covers_now() is False

        assert "Manual cover close" in caplog.text

    async def test_nothing_happens_without_any_daily_cover(self, caplog):
        hass, manager = self._manager([])

        with caplog.at_level("WARNING"):
            assert await manager.async_open_covers_now() is False

        hass.services.async_call.assert_not_called()
        assert "no cover configured" in caplog.text


class TestNextModeTimerScheduling:
    """Verify that a one-shot timer is scheduled/cancelled at _next_mode_at."""

    def test_timer_scheduled_when_next_mode_at_is_set(self):
        """After async_update_data, a cancel function is stored when next_mode_at is set."""
        hass = make_mock_hass()
        hass.states.get.return_value = make_calendar_state(state="off")
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())

        future_time = datetime(2026, 3, 11, 18, 0, 0)
        cancel_mock = MagicMock()

        with (
            patch("custom_components.homeshift.coordinator.dt_util") as mock_dt,
            patch(
                "custom_components.homeshift.coordinator.async_track_point_in_time",
                return_value=cancel_mock,
            ) as mock_track,
        ):
            mock_dt.now.return_value = datetime(2026, 3, 11, 9, 0, 0)
            coordinator._next_mode_at = future_time
            coordinator._next_mode = "Maison"
            coordinator._schedule_next_mode_timer()

        mock_track.assert_called_once()
        assert coordinator._cancel_next_mode_timer is cancel_mock

    def test_previous_timer_cancelled_before_rescheduling(self):
        """Calling _schedule_next_mode_timer twice cancels the first timer."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())

        first_cancel = MagicMock()
        second_cancel = MagicMock()

        with patch(
            "custom_components.homeshift.coordinator.async_track_point_in_time",
            side_effect=[first_cancel, second_cancel],
        ):
            coordinator._next_mode_at = datetime(2026, 3, 11, 18, 0, 0)
            coordinator._schedule_next_mode_timer()
            assert coordinator._cancel_next_mode_timer is first_cancel

            coordinator._next_mode_at = datetime(2026, 3, 11, 19, 0, 0)
            coordinator._schedule_next_mode_timer()

        first_cancel.assert_called_once()
        assert coordinator._cancel_next_mode_timer is second_cancel

    def test_no_timer_scheduled_when_next_mode_at_is_none(self):
        """When _next_mode_at is None, _schedule_next_mode_timer does nothing."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        coordinator._next_mode_at = None

        with patch(
            "custom_components.homeshift.coordinator.async_track_point_in_time"
        ) as mock_track:
            coordinator._schedule_next_mode_timer()

        mock_track.assert_not_called()
        assert coordinator._cancel_next_mode_timer is None

    def test_cancel_clears_pending_timer(self):
        """async_cancel_next_mode_timer calls the cancel function and clears it."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())

        cancel_fn = MagicMock()
        coordinator._cancel_next_mode_timer = cancel_fn

        coordinator.async_cancel_next_mode_timer()

        cancel_fn.assert_called_once()
        assert coordinator._cancel_next_mode_timer is None

    def test_cancel_is_no_op_when_no_timer(self):
        """async_cancel_next_mode_timer is safe to call when no timer is pending."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        assert coordinator._cancel_next_mode_timer is None
        coordinator.async_cancel_next_mode_timer()  # must not raise
        assert coordinator._cancel_next_mode_timer is None

    def test_timer_fires_and_triggers_sync(self):
        """When the timer callback fires, async_sync_calendar is scheduled."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())

        captured_callbacks = []

        def _fake_track(h, cb, fire_at):
            captured_callbacks.append(cb)
            return MagicMock()

        coordinator._next_mode_at = datetime(2026, 3, 11, 18, 0, 0)
        coordinator._next_mode = "Maison"

        with patch(
            "custom_components.homeshift.coordinator.async_track_point_in_time",
            side_effect=_fake_track,
        ):
            coordinator._schedule_next_mode_timer()

        assert len(captured_callbacks) == 1

        # Simulate the timer firing
        coordinator.config_entry.async_create_background_task = MagicMock()
        with patch.object(coordinator, "async_sync_calendar", new_callable=AsyncMock):
            captured_callbacks[0](datetime(2026, 3, 11, 18, 0, 0))

        coordinator.config_entry.async_create_background_task.assert_called_once()
        assert coordinator._cancel_next_mode_timer is None


# ---------------------------------------------------------------------------
# Cover open/close datetime helpers
# ---------------------------------------------------------------------------

class TestCoverOpenCloseDatetime:
    """Verify CoverManager.open_datetime()/close_datetime() combine today's HH:MM with now's date/tz."""

    def test_open_datetime_combines_time_with_now(self):
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        coordinator._cover_manager.cover_open_time = "08:30"

        result = coordinator._cover_manager.open_datetime(datetime(2026, 7, 1, 0, 5, 0))

        assert result == datetime(2026, 7, 1, 8, 30, 0)

    def test_close_datetime_combines_time_with_now(self):
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        coordinator._cover_manager.daily_close_time = "21:26"

        result = coordinator._cover_manager.close_datetime(datetime(2026, 7, 1, 0, 5, 0))

        assert result == datetime(2026, 7, 1, 21, 26, 0)

    def test_open_datetime_none_when_not_configured(self):
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        coordinator._cover_manager.cover_open_time = None

        assert coordinator._cover_manager.open_datetime(datetime(2026, 7, 1, 0, 5, 0)) is None

    def test_close_datetime_none_when_not_configured(self):
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        coordinator._cover_manager.daily_close_time = None

        assert coordinator._cover_manager.close_datetime(datetime(2026, 7, 1, 0, 5, 0)) is None

    def test_open_datetime_preserves_tzinfo(self):
        from datetime import timedelta as tdelta

        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        coordinator._cover_manager.cover_open_time = "08:30"
        now = datetime(2026, 7, 1, 0, 5, 0, tzinfo=timezone(tdelta(hours=2)))

        result = coordinator._cover_manager.open_datetime(now)

        assert result.tzinfo == now.tzinfo


# ---------------------------------------------------------------------------
# Cover open/close timer scheduling
# ---------------------------------------------------------------------------

class TestCoverTimerScheduling:
    """Verify precise one-shot timers fire cover open/close exactly on time (see _schedule_cover_timers).

    Without these, actions would wait for the next ~5-minute poll cycle.
    """

    def test_timers_scheduled_when_open_and_close_times_are_set(self):
        """Both open and close timers are scheduled when both times are configured."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        coordinator._cover_manager.cover_open_time = "08:30"
        coordinator._cover_manager.daily_close_time = "21:26"

        open_cancel = MagicMock()
        close_cancel = MagicMock()

        with (
            patch("custom_components.homeshift.coordinator.dt_util") as mock_dt,
            patch(
                "custom_components.homeshift.coordinator.async_track_point_in_time",
                side_effect=[open_cancel, close_cancel],
            ) as mock_track,
        ):
            mock_dt.now.return_value = datetime(2026, 7, 1, 0, 5, 0)
            coordinator._schedule_cover_timers()

        assert mock_track.call_count == 2
        assert coordinator._cancel_cover_open_timer is open_cancel
        assert coordinator._cancel_cover_close_timer is close_cancel

    def test_no_timer_scheduled_when_time_is_none(self):
        """A None open/close time (e.g. mode resolved to 'skip') schedules no timer for it."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        coordinator._cover_manager.cover_open_time = None
        coordinator._cover_manager.daily_close_time = "21:26"

        with (
            patch("custom_components.homeshift.coordinator.dt_util") as mock_dt,
            patch(
                "custom_components.homeshift.coordinator.async_track_point_in_time",
                return_value=MagicMock(),
            ) as mock_track,
        ):
            mock_dt.now.return_value = datetime(2026, 7, 1, 0, 5, 0)
            coordinator._schedule_cover_timers()

        assert mock_track.call_count == 1
        assert coordinator._cancel_cover_open_timer is None
        assert coordinator._cancel_cover_close_timer is not None

    def test_previous_timers_cancelled_before_rescheduling(self):
        """A second call cancels the previously scheduled timers first."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        coordinator._cover_manager.cover_open_time = "08:30"
        coordinator._cover_manager.daily_close_time = "21:26"

        first_open, first_close = MagicMock(), MagicMock()
        second_open, second_close = MagicMock(), MagicMock()

        with (
            patch("custom_components.homeshift.coordinator.dt_util") as mock_dt,
            patch(
                "custom_components.homeshift.coordinator.async_track_point_in_time",
                side_effect=[first_open, first_close, second_open, second_close],
            ),
        ):
            mock_dt.now.return_value = datetime(2026, 7, 1, 0, 5, 0)
            coordinator._schedule_cover_timers()
            coordinator._schedule_cover_timers()

        first_open.assert_called_once()
        first_close.assert_called_once()
        assert coordinator._cancel_cover_open_timer is second_open
        assert coordinator._cancel_cover_close_timer is second_close

    def test_cancel_clears_both_pending_timers(self):
        """async_cancel_cover_timers calls both cancel functions and clears them."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        open_cancel, close_cancel = MagicMock(), MagicMock()
        coordinator._cancel_cover_open_timer = open_cancel
        coordinator._cancel_cover_close_timer = close_cancel

        coordinator.async_cancel_cover_timers()

        open_cancel.assert_called_once()
        close_cancel.assert_called_once()
        assert coordinator._cancel_cover_open_timer is None
        assert coordinator._cancel_cover_close_timer is None

    def test_cancel_is_no_op_when_no_timers(self):
        """async_cancel_cover_timers is safe to call when no timer is pending."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        coordinator.async_cancel_cover_timers()  # must not raise
        assert coordinator._cancel_cover_open_timer is None
        assert coordinator._cancel_cover_close_timer is None

    def test_timer_fires_and_schedules_cover_checks(self):
        """When a cover timer fires, _async_run_cover_checks is scheduled as a task."""
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        coordinator._cover_manager.cover_open_time = "08:30"

        captured_callbacks = []

        def _fake_track(h, cb, fire_at):
            captured_callbacks.append(cb)
            return MagicMock()

        with (
            patch("custom_components.homeshift.coordinator.dt_util") as mock_dt,
            patch(
                "custom_components.homeshift.coordinator.async_track_point_in_time",
                side_effect=_fake_track,
            ),
        ):
            mock_dt.now.return_value = datetime(2026, 7, 1, 0, 5, 0)
            coordinator._schedule_cover_timers()

        assert len(captured_callbacks) == 1

        coordinator.config_entry.async_create_background_task = MagicMock()
        with patch.object(coordinator, "_async_run_cover_checks", new=MagicMock()):
            captured_callbacks[0](datetime(2026, 7, 1, 8, 30, 0))

        coordinator.config_entry.async_create_background_task.assert_called_once()


class TestAsyncRunCoverChecks:
    """Verify _async_run_cover_checks() runs the daily schedule before heat protection.

    Order matters: it prevents a proactive heat-protection close (which fires
    at the same open_time) from being immediately undone by the daily
    schedule's own group-open action firing right after in the same cycle.
    """

    async def test_daily_schedule_runs_before_heat_protection(self):
        hass = make_mock_hass()
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())

        call_order = []
        coordinator._cover_manager.async_check_daily_schedule = AsyncMock(
            side_effect=lambda now: call_order.append("daily_schedule")
        )
        coordinator._cover_manager.async_check_heat_protection = AsyncMock(
            side_effect=lambda now: call_order.append("heat_protection")
        )

        await coordinator._async_run_cover_checks()

        assert call_order == ["daily_schedule", "heat_protection"]


class TestCoverCheckOrderInPeriodicPoll:
    """Verify the periodic poll (_async_update_data) also checks the daily schedule before heat protection."""

    async def test_daily_schedule_runs_before_heat_protection_in_periodic_poll(self):
        hass = make_mock_hass()
        hass.states.get.return_value = make_calendar_state(state="off")
        hass.services.async_call = AsyncMock(return_value={})
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())

        call_order = []
        coordinator._cover_manager.async_check_daily_schedule = AsyncMock(
            side_effect=lambda now: call_order.append("daily_schedule")
        )
        coordinator._cover_manager.async_check_heat_protection = AsyncMock(
            side_effect=lambda now: call_order.append("heat_protection")
        )

        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 3, 11, 12, 0, 0)
            await coordinator.async_update_data()

        assert call_order == ["daily_schedule", "heat_protection"]
# ---------------------------------------------------------------------------
# Daily cover schedule — individual covers & window sensors
# ---------------------------------------------------------------------------

class TestDailyCoverIndividualCovers:
    """Verify individually-configured covers are driven alongside the group, and
    that the evening close skips any cover whose window sensor reports the
    window open (warning instead of a close command).
    """

    def _make_entry(self, items, entities=None):
        from custom_components.homeshift.const import (
            CONF_DAILY_COVER_ITEMS,
        )
        entry = make_mock_entry()
        # `entities` are plain covers (no sensor, no button); `items` carry the
        # per-cover settings under test.
        entry.options = {CONF_DAILY_COVER_ITEMS: _cover_items(*(entities or [])) + items}
        return entry

    def _make_coordinator(self, hass, entry, open_time="08:30", close_time="21:40"):
        coordinator = HomeShiftCoordinator(hass, entry)
        coordinator._cover_manager.cover_open_time = open_time
        coordinator._cover_manager.daily_close_time = close_time
        # Already opened today, so the close action is what's under test.
        coordinator._cover_manager._daily_opened_date = date(2026, 7, 1)
        return coordinator

    def _hass_with_states(self, states: dict):
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.side_effect = states_get(states)
        return hass

    def _entity_state(self, value: str, members=None):
        state = MagicMock()
        state.state = value
        state.attributes = {"entity_id": members} if members is not None else {}
        return state

    async def _run_close(self, coordinator):
        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 40, 0))

    async def test_every_configured_cover_is_opened(self):
        """Every cover of the list is opened, in configured order, each by its own call."""
        hass = self._hass_with_states({})
        entry = self._make_entry(
            [{"cover": "cover.chambre", "window_sensor": "binary_sensor.fenetre_chambre"}],
            entities=["cover.volets"],
        )
        coordinator = self._make_coordinator(hass, entry)
        coordinator._cover_manager._daily_opened_date = None

        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 30, 0))

        calls = hass.services.async_call.call_args_list
        assert [(call.args[1], call.args[2]["entity_id"]) for call in calls] == [
            ("open_cover", ["cover.volets"]),
            ("open_cover", ["cover.chambre"]),
        ]

    async def test_closes_individual_cover_when_window_is_closed(self):
        """A cover whose window sensor reads 'off' closes normally."""
        hass = self._hass_with_states({"binary_sensor.fenetre_chambre": self._entity_state("off")})
        entry = self._make_entry([{"cover": "cover.chambre", "window_sensor": "binary_sensor.fenetre_chambre"}])
        coordinator = self._make_coordinator(hass, entry)

        await self._run_close(coordinator)

        call = hass.services.async_call.call_args
        assert call.args[1] == "close_cover"
        assert call.args[2]["entity_id"] == ["cover.chambre"]

    async def test_skips_cover_whose_window_is_open_and_warns(self, caplog):
        """The open-window cover is left out of the close call, with a warning."""
        hass = self._hass_with_states(
            {
                "binary_sensor.fenetre_chambre": self._entity_state("on"),
                "binary_sensor.fenetre_salon": self._entity_state("off"),
            }
        )
        entry = self._make_entry(
            [
                {"cover": "cover.chambre", "window_sensor": "binary_sensor.fenetre_chambre"},
                {"cover": "cover.salon", "window_sensor": "binary_sensor.fenetre_salon"},
            ]
        )
        coordinator = self._make_coordinator(hass, entry)

        with caplog.at_level("WARNING"):
            await self._run_close(coordinator)

        call = hass.services.async_call.call_args
        assert call.args[2]["entity_id"] == ["cover.salon"]
        assert "cover.chambre" in caplog.text
        assert "window open" in caplog.text

    async def test_cover_without_window_sensor_always_closes(self):
        """An individual cover configured without a sensor is never skipped."""
        hass = self._hass_with_states({})
        entry = self._make_entry([{"cover": "cover.bureau", "window_sensor": ""}])
        coordinator = self._make_coordinator(hass, entry)

        await self._run_close(coordinator)

        assert hass.services.async_call.call_args.args[2]["entity_id"] == ["cover.bureau"]

    async def test_unavailable_window_sensor_closes_anyway_and_warns(self, caplog):
        """An unavailable sensor can't prove the window is open — the cover closes, with a warning."""
        hass = self._hass_with_states(
            {"binary_sensor.fenetre_chambre": self._entity_state("unavailable")}
        )
        entry = self._make_entry([{"cover": "cover.chambre", "window_sensor": "binary_sensor.fenetre_chambre"}])
        coordinator = self._make_coordinator(hass, entry)

        with caplog.at_level("WARNING"):
            await self._run_close(coordinator)

        assert hass.services.async_call.call_args.args[2]["entity_id"] == ["cover.chambre"]
        assert "unavailable" in caplog.text

    async def test_no_close_call_when_every_cover_is_blocked(self, caplog):
        """Nothing is closed (and no empty service call is sent) when all windows are open."""
        hass = self._hass_with_states({"binary_sensor.fenetre_chambre": self._entity_state("on")})
        entry = self._make_entry([{"cover": "cover.chambre", "window_sensor": "binary_sensor.fenetre_chambre"}])
        coordinator = self._make_coordinator(hass, entry)

        with caplog.at_level("WARNING"):
            await self._run_close(coordinator)

        hass.services.async_call.assert_not_called()
        assert "nothing closed" in caplog.text.lower()
        # The day is still marked done — a skipped cover isn't retried later that night.
        assert coordinator._cover_manager._daily_closed_date == date(2026, 7, 1)

    async def test_a_group_entity_is_closed_as_configured(self):
        """A group entity is one cover like any other: it is not looked inside.

        The cover listed with its own sensor is skipped, but the group
        'cover.volets' is still closed as a whole — to actually keep a cover
        up, list it on its own and drop it from the group.
        """
        hass = self._hass_with_states({"binary_sensor.fenetre_chambre": self._entity_state("on")})
        entry = self._make_entry(
            [{"cover": "cover.chambre", "window_sensor": "binary_sensor.fenetre_chambre"}],
            entities=["cover.volets"],
        )
        coordinator = self._make_coordinator(hass, entry)

        await self._run_close(coordinator)

        assert hass.services.async_call.call_args.args[2]["entity_id"] == ["cover.volets"]

    async def test_a_cover_closed_by_hand_does_not_stop_the_others(self):
        """A cover lowered before the close time is left alone; the others still close."""
        hass = self._hass_with_states({"cover.chambre": self._entity_state("closed")})
        entry = self._make_entry([], entities=["cover.salon", "cover.chambre", "cover.bureau"])
        coordinator = self._make_coordinator(hass, entry)

        await self._run_close(coordinator)

        calls = [c.args[2]["entity_id"] for c in hass.services.async_call.call_args_list]
        assert calls == [["cover.salon"], ["cover.bureau"]]
        assert coordinator._cover_manager._daily_closed_date == date(2026, 7, 1)

    async def test_one_failing_cover_does_not_hold_back_the_others(self):
        """Each cover gets its own call; a failure is retried for that cover only."""
        from homeassistant.exceptions import HomeAssistantError

        states = {}
        hass = self._hass_with_states(states)

        async def _call(domain, service, data=None, **kwargs):
            if data["entity_id"] == ["cover.salon"]:
                raise HomeAssistantError("Cover already closed")
            states[data["entity_id"][0]] = self._entity_state("closed")

        hass.services.async_call.side_effect = _call
        entry = self._make_entry([], entities=["cover.salon", "cover.chambre"])
        coordinator = self._make_coordinator(hass, entry)

        await self._run_close(coordinator)

        calls = [c.args[2]["entity_id"] for c in hass.services.async_call.call_args_list]
        assert calls == [["cover.salon"], ["cover.chambre"]]
        assert coordinator._cover_manager.missed_closes == ["cover.salon"]

        hass.services.async_call.reset_mock()
        hass.services.async_call.side_effect = None
        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 45, 0))

        calls = [c.args[2]["entity_id"] for c in hass.services.async_call.call_args_list]
        assert calls == [["cover.salon"]]
        assert coordinator._cover_manager.missed_closes == []

    async def test_schedule_is_computed_with_individual_covers_only(self):
        """Individual covers alone are enough to configure the daily schedule (no group needed)."""
        hass = make_mock_hass()
        sun_state = MagicMock()
        sun_state.attributes = {"next_setting": "2026-07-01T19:30:00+00:00"}
        hass.states.get.side_effect = lambda eid: sun_state if eid == "sun.sun" else None
        entry = self._make_entry([{"cover": "cover.chambre", "window_sensor": ""}], entities=[])

        coordinator = HomeShiftCoordinator(hass, entry)
        with patch("custom_components.homeshift.cover_manager.dt_util") as mock_dt:
            from datetime import timezone, timedelta as tdelta
            tz_paris = timezone(tdelta(hours=2))
            mock_dt.as_local.side_effect = lambda dt: dt.astimezone(tz_paris)
            await coordinator._cover_manager.async_compute_daily_schedule(
                    datetime(2026, 7, 1, 0, 5, 0), day_mode_key="home"
                )

        # the exact minute depends on the location; that it was computed is the point
        assert coordinator._cover_manager.daily_close_time is not None
class TestDailyCoverMyPositionButton:
    """A cover configured with a My position button closes to that position
    (a button press) instead of receiving close_cover.
    """

    def _make_entry(self, items, entities=None):
        from custom_components.homeshift.const import (
            CONF_DAILY_COVER_ITEMS,
        )
        entry = make_mock_entry()
        # `entities` are plain covers (no sensor, no button); `items` carry the
        # per-cover settings under test.
        entry.options = {CONF_DAILY_COVER_ITEMS: _cover_items(*(entities or [])) + items}
        return entry

    def _make_coordinator(self, hass, entry):
        coordinator = HomeShiftCoordinator(hass, entry)
        coordinator._cover_manager.cover_open_time = "08:30"
        coordinator._cover_manager.daily_close_time = "21:40"
        coordinator._cover_manager._daily_opened_date = date(2026, 7, 1)
        return coordinator

    def _hass_with_states(self, states=None):
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.side_effect = states_get(states or {})
        return hass

    def _entity_state(self, value: str, members=None):
        state = MagicMock()
        state.state = value
        state.attributes = {"entity_id": members} if members is not None else {}
        return state

    async def _run_close(self, coordinator):
        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 40, 0))

    def _calls(self, hass):
        return [(c.args[0], c.args[1], c.args[2]["entity_id"]) for c in hass.services.async_call.call_args_list]

    async def test_presses_the_button_instead_of_closing(self):
        """The cover gets a button press, and no close_cover at all."""
        hass = self._hass_with_states()
        entry = self._make_entry(
            [{"cover": "cover.salon", "window_sensor": "", "my_button": "button.my_salon"}]
        )
        coordinator = self._make_coordinator(hass, entry)

        await self._run_close(coordinator)

        assert self._calls(hass) == [("button", "press", "button.my_salon")]

    async def test_other_covers_still_close_normally(self):
        """Only the My-button cover is diverted; the rest are closed in one call."""
        hass = self._hass_with_states()
        entry = self._make_entry(
            [
                {"cover": "cover.salon", "window_sensor": "", "my_button": "button.my_salon"},
                {"cover": "cover.chambre", "window_sensor": "", "my_button": ""},
            ]
        )
        coordinator = self._make_coordinator(hass, entry)

        await self._run_close(coordinator)

        assert self._calls(hass) == [
            ("cover", "close_cover", ["cover.chambre"]),
            ("button", "press", "button.my_salon"),
        ]

    async def test_open_window_wins_over_the_button(self, caplog):
        """A cover behind an open window is skipped entirely — no press either."""
        hass = self._hass_with_states({"binary_sensor.f": self._entity_state("on")})
        entry = self._make_entry(
            [{"cover": "cover.salon", "window_sensor": "binary_sensor.f", "my_button": "button.my_salon"}]
        )
        coordinator = self._make_coordinator(hass, entry)

        with caplog.at_level("WARNING"):
            await self._run_close(coordinator)

        hass.services.async_call.assert_not_called()
        assert "window open" in caplog.text

    async def test_each_cover_gets_its_own_button_press(self):
        """Two My-position covers produce one press each, and no close_cover."""
        hass = self._hass_with_states()
        entry = self._make_entry(
            [
                {"cover": "cover.salon", "window_sensor": "", "my_button": "button.my_salon"},
                {"cover": "cover.bureau", "window_sensor": "", "my_button": "button.my_bureau"},
            ]
        )
        coordinator = self._make_coordinator(hass, entry)

        await self._run_close(coordinator)

        assert self._calls(hass) == [
            ("button", "press", "button.my_salon"),
            ("button", "press", "button.my_bureau"),
        ]

    async def test_a_closed_cover_gets_no_press(self):
        """Pressing My on a closed cover would raise it to its favourite position."""
        hass = self._hass_with_states({"cover.salon": self._entity_state("closed")})
        entry = self._make_entry(
            [{"cover": "cover.salon", "window_sensor": "", "my_button": "button.my_salon"}],
            entities=["cover.chambre"],
        )
        coordinator = self._make_coordinator(hass, entry)

        await self._run_close(coordinator)

        assert self._calls(hass) == [("cover", "close_cover", ["cover.chambre"])]

    async def test_morning_open_is_unaffected_by_the_button(self):
        """The My button only changes how a cover closes — it still opens normally."""
        hass = self._hass_with_states()
        entry = self._make_entry(
            [{"cover": "cover.salon", "window_sensor": "", "my_button": "button.my_salon"}]
        )
        coordinator = self._make_coordinator(hass, entry)
        coordinator._cover_manager._daily_opened_date = None

        await coordinator._cover_manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 30, 0))

        assert self._calls(hass) == [("cover", "open_cover", ["cover.salon"])]

    async def test_day_is_marked_done_when_only_a_button_was_pressed(self):
        """A press alone still counts as today's close (no warning, no retry)."""
        hass = self._hass_with_states()
        entry = self._make_entry(
            [{"cover": "cover.salon", "window_sensor": "", "my_button": "button.my_salon"}]
        )
        coordinator = self._make_coordinator(hass, entry)

        await self._run_close(coordinator)

        assert coordinator._cover_manager._daily_closed_date == date(2026, 7, 1)
class TestHeatProtectionResetIsPerCalendarDay:
    """async_compute_daily_schedule() rearms heat protection only on a real new day.

    The coordinator's "new day" detection is in-memory (_today_date starts as
    None), so every HA restart re-runs the new-day path for today. Clearing
    _heat_closed there would let heat protection close a cover a second time
    the same day — the one thing it promises never to do.
    """

    def _make_entry(self):
        from custom_components.homeshift.const import (
            CONF_DAILY_COVER_ITEMS,
            CONF_DAILY_COVER_OPEN_TIME_MAP,
            CONF_SUNRISE_EARLIEST,
        )
        entry = make_mock_entry()
        entry.options = {
            CONF_DAILY_COVER_ITEMS: _cover_items("cover.volets"),
            CONF_DAILY_COVER_OPEN_TIME_MAP: "home:08:30",
            CONF_SUNRISE_EARLIEST: "07:10:00",
        }
        return entry

    def _sun_hass(self):
        hass = make_mock_hass()
        sun_state = MagicMock()
        sun_state.attributes = {
            "next_setting": "2026-07-01T19:30:00+00:00",
            "next_rising": "2026-07-01T05:45:00+00:00",
        }
        hass.states.get.side_effect = lambda eid: sun_state if eid == "sun.sun" else None
        return hass

    async def _compute(self, manager, now):
        with (
            patch("custom_components.homeshift.cover_manager.dt_util") as mock_dt,
            patch("custom_components.homeshift.cover_manager.sunrise_time", return_value=None),
        ):
            from datetime import timezone, timedelta as tdelta
            tz_paris = timezone(tdelta(hours=2))
            mock_dt.as_local.side_effect = lambda dt: dt.astimezone(tz_paris)
            await manager.async_compute_daily_schedule(now, "home")

    def _manager(self):
        coordinator = HomeShiftCoordinator(self._sun_hass(), self._make_entry())
        manager = coordinator._cover_manager
        manager._async_save_state = AsyncMock()
        return manager

    async def test_same_day_recompute_keeps_the_closed_flag(self):
        """HA restarts at 15:00: the schedule is recomputed, the flag survives."""
        manager = self._manager()
        # state restored from storage after the restart
        manager._heat_closed = True
        manager._schedule_computed_date = date(2026, 7, 1)

        await self._compute(manager, datetime(2026, 7, 1, 15, 0, 0))

        assert manager._heat_closed is True
        # the times are still recomputed — they are not persisted
        assert manager.daily_close_time is not None

    async def test_new_day_recompute_clears_the_closed_flag(self):
        """Next morning: heat protection starts over."""
        manager = self._manager()
        manager._heat_closed = True
        manager._schedule_computed_date = date(2026, 6, 30)

        await self._compute(manager, datetime(2026, 7, 1, 0, 5, 0))

        assert manager._heat_closed is False
        assert manager._schedule_computed_date == date(2026, 7, 1)

    async def test_first_ever_run_clears_the_flag_and_records_the_day(self):
        """With nothing persisted yet, the first compute behaves like a new day."""
        manager = self._manager()
        manager._heat_closed = True  # would be False in practice; proves the reset runs

        await self._compute(manager, datetime(2026, 7, 1, 0, 5, 0))

        assert manager._heat_closed is False
        assert manager._schedule_computed_date == date(2026, 7, 1)

    async def test_the_day_is_persisted_on_the_flip(self):
        """The new day is written to storage, so the next restart sees it."""
        manager = self._manager()
        manager._schedule_computed_date = date(2026, 6, 30)

        await self._compute(manager, datetime(2026, 7, 1, 0, 5, 0))

        manager._async_save_state.assert_awaited()

    async def test_restore_reads_back_the_computed_day(self):
        """async_restore_state picks the date up from storage."""
        manager = self._manager()
        manager._store.async_load = AsyncMock(
            return_value={"heat_closed": True, "schedule_computed_date": "2026-07-01"}
        )

        await manager.async_restore_state()

        assert manager._heat_closed is True
        assert manager._schedule_computed_date == date(2026, 7, 1)
class TestCoverActionsAreNotSentTwice:
    """Overlapping runs must not send the same once-per-day command twice.

    The daily open/close is triggered from the precise one-shot timer AND the
    periodic poll, and heat protection additionally from every temperature
    change. Each guard is written only after its service call is awaited, so
    without serialization two overlapping runs both pass the guard.
    """

    def _slow_hass(self, states=None):
        hass = make_mock_hass()

        async def _slow_call(*_args, **_kwargs):
            await asyncio.sleep(0)  # yield control mid-call, like a real service

        hass.services.async_call = AsyncMock(side_effect=_slow_call)
        hass.states.get.side_effect = states_get(states or {})
        return hass

    def _temp_state(self, value):
        state = MagicMock()
        state.state = str(value)
        return state

    def _daily_manager(self, hass):
        from custom_components.homeshift.const import CONF_DAILY_COVER_ITEMS

        entry = make_mock_entry()
        entry.options = {CONF_DAILY_COVER_ITEMS: _cover_items("cover.volets")}
        manager = HomeShiftCoordinator(hass, entry)._cover_manager
        manager._async_save_state = AsyncMock()
        manager.cover_open_time = "08:30"
        manager.daily_close_time = "21:40"
        return manager

    async def test_two_overlapping_closes_send_one_command(self):
        """The close timer and the periodic poll landing together."""
        hass = self._slow_hass()
        manager = self._daily_manager(hass)
        manager._daily_opened_date = date(2026, 7, 1)

        await asyncio.gather(
                manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 40, 0)),
                manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 40, 1)),
            )

        assert hass.services.async_call.await_count == 1
        assert manager._daily_closed_date == date(2026, 7, 1)

    async def test_two_overlapping_opens_send_one_command(self):
        """Same race on the morning open."""
        hass = self._slow_hass()
        manager = self._daily_manager(hass)

        await asyncio.gather(
                manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 30, 0)),
                manager.async_check_daily_schedule(datetime(2026, 7, 1, 8, 30, 1)),
            )

        assert hass.services.async_call.await_count == 1
        assert hass.services.async_call.await_args.args[1] == "open_cover"

    async def test_two_overlapping_temperature_changes_close_once(self):
        """Two sensor updates in the same tick must not close the cover twice."""
        from custom_components.homeshift.const import (
            CONF_COVER_ENTITIES,
            CONF_COVER_TEMP_SENSOR,
            CONF_COVER_TEMP_THRESHOLD,
            CONF_DAILY_COVER_ITEMS,
        )

        hass = self._slow_hass({"sensor.temp": self._temp_state(35.0)})
        entry = make_mock_entry()
        entry.options = {
            CONF_COVER_ENTITIES: ["cover.salon"],
            CONF_COVER_TEMP_SENSOR: "sensor.temp",
            CONF_COVER_TEMP_THRESHOLD: 30.0,
            CONF_DAILY_COVER_ITEMS: [],
        }
        manager = HomeShiftCoordinator(hass, entry)._cover_manager
        manager._async_save_state = AsyncMock()
        manager.cover_open_time = "08:30"
        manager.daily_close_time = "21:40"

        await asyncio.gather(
                manager.async_check_heat_protection(datetime(2026, 7, 1, 14, 0, 0)),
                manager.async_check_heat_protection(datetime(2026, 7, 1, 14, 0, 1)),
            )

        assert hass.services.async_call.await_count == 1
        assert manager._heat_closed is True
class TestDebugLogsDoNotDoWorkWhenDisabled:
    """Log arguments are evaluated before the call, so building them costs the
    same whether or not debug logging is on. The two collection-building
    arguments in the hot path (every poll) are now guarded.
    """

    def _coordinator_and_result(self):
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock(
            return_value={"calendar.teletravail": {"events": [{"summary": "A", "start": "x", "end": "y"}]}}
        )
        return HomeShiftCoordinator(hass, make_mock_entry())

    async def test_event_summary_is_not_built_when_debug_is_off(self):
        import custom_components.homeshift.coordinator as coord_module

        coordinator = self._coordinator_and_result()
        with (
            patch.object(coord_module._LOGGER, "isEnabledFor", return_value=False),
            patch.object(coord_module.HomeShiftCoordinator, "_summarize_events_for_log") as summarize,
        ):
            events = await coordinator._async_get_upcoming_events(
                    "calendar.teletravail", datetime(2026, 7, 1), datetime(2026, 7, 2)
                )

        summarize.assert_not_called()
        assert len(events) == 1  # the events themselves are still returned

    async def test_event_summary_is_built_when_debug_is_on(self):
        import custom_components.homeshift.coordinator as coord_module

        coordinator = self._coordinator_and_result()
        with (
            patch.object(coord_module._LOGGER, "isEnabledFor", return_value=True),
            patch.object(coord_module.HomeShiftCoordinator, "_summarize_events_for_log") as summarize,
        ):
            await coordinator._async_get_upcoming_events(
                    "calendar.teletravail", datetime(2026, 7, 1), datetime(2026, 7, 2)
                )

        summarize.assert_called_once()
class TestSteadyStatePollIsQuiet:
    """A poll where nothing happened must not write to the log at INFO.

    The coordinator polls every 5 minutes; logging "unchanged" and the
    recomputed prediction at INFO each time produced hundreds of identical
    lines a day in home-assistant.log.
    """

    def _coordinator(self, hass):
        coordinator = HomeShiftCoordinator(hass, make_mock_entry())
        coordinator.async_refresh_schedulers = AsyncMock()
        coordinator._async_save_state = AsyncMock()
        return coordinator

    async def _poll(self, coordinator, now):
        with patch("custom_components.homeshift.coordinator.dt_util") as mock_dt:
            mock_dt.now.return_value = now
            await coordinator.async_update_data()

    def _infos(self, caplog):
        return [
            record.getMessage()
            for record in caplog.records
            if record.levelname == "INFO" and "coordinator" in record.name
        ]

    async def test_second_identical_poll_logs_nothing_at_info(self, caplog):
        hass = make_mock_hass()
        hass.states.get.return_value = make_calendar_state(state="off")
        hass.services.async_call = AsyncMock(return_value={})
        coordinator = self._coordinator(hass)

        # First poll of the day: legitimately logs the new day and the first
        # prediction.
        with caplog.at_level("DEBUG"):
            await self._poll(coordinator, datetime(2026, 3, 4, 10, 0, 0))
            caplog.clear()
            await self._poll(coordinator, datetime(2026, 3, 4, 10, 5, 0))

        assert self._infos(caplog) == []

    async def test_a_changed_prediction_is_still_logged_at_info(self, caplog):
        hass = make_mock_hass()
        hass.states.get.return_value = make_calendar_state(state="off")
        hass.services.async_call = AsyncMock(return_value={})
        coordinator = self._coordinator(hass)

        with caplog.at_level("DEBUG"):
            await self._poll(coordinator, datetime(2026, 3, 4, 10, 0, 0))
            caplog.clear()
            # a different prediction than the one already reported
            coordinator._last_logged_prediction = ("Something else", None)
            await self._poll(coordinator, datetime(2026, 3, 4, 10, 5, 0))

        assert any("next_mode=" in message for message in self._infos(caplog))
class TestPreparedEventViews:
    """_prepare_events / _prepare_active_event parse once what _mode_at_time
    used to reparse for every inflection point of the next seven days."""

    def _coordinator(self):
        return HomeShiftCoordinator(make_mock_hass(), make_mock_entry())

    def test_event_is_parsed_into_naive_bounds_and_mapped_mode(self):
        coordinator = self._coordinator()
        prepared = coordinator._prepare_events(
            [{"summary": "Journée Télétravail", "start": "2026-03-04T09:00:00+01:00", "end": "2026-03-04T18:00:00+01:00"}],
            None,
        )
        (start, end, mode, all_day), = prepared
        assert (start.hour, end.hour) == (9, 18)
        assert start.tzinfo is None  # comparisons are done naive
        assert mode == "Télétravail"
        assert all_day is False

    def test_unmapped_summary_yields_no_mode(self):
        coordinator = self._coordinator()
        (_, _, mode, _), = coordinator._prepare_events(
            [{"summary": "Dentiste", "start": "2026-03-04T09:00:00+01:00", "end": "2026-03-04T10:00:00+01:00"}],
            None,
        )
        assert mode is None

    def test_all_day_event_is_flagged_and_unparseable_bounds_are_none(self):
        coordinator = self._coordinator()
        prepared = coordinator._prepare_events(
            [
                {"summary": "Vacances", "start": "2026-03-04", "end": "2026-03-05"},
                {"summary": "Vacances", "start": "not-a-date", "end": ""},
            ],
            None,
        )
        assert prepared[0][3] is True
        assert prepared[1][0] is None and prepared[1][1] is None

    def test_active_event_window_is_parsed_with_its_mode(self):
        coordinator = self._coordinator()
        state = make_calendar_state(
            state="on", message="Télétravail",
            start_time="2026-03-04 09:00:00", end_time="2026-03-04 18:00:00",
        )
        start, end, mode = coordinator._prepare_active_event(state)
        assert (start.hour, end.hour) == (9, 18)
        assert mode == "Télétravail"

    def test_active_event_is_none_when_off_or_unparseable(self):
        coordinator = self._coordinator()
        assert coordinator._prepare_active_event(None) is None
        assert coordinator._prepare_active_event(make_calendar_state(state="off")) is None
        assert coordinator._prepare_active_event(
            make_calendar_state(state="on", message="x", start_time="nope", end_time="nope")
        ) is None


# ---------------------------------------------------------------------------
# Evening close on a sun elevation instead of sunset + offset
# ---------------------------------------------------------------------------

class TestDailyCoverCloseOnSunElevation:
    """The evening close fires when the setting sun reaches the configured elevation."""

    def _make_entry(self, elevation=None):
        from custom_components.homeshift.const import (
            CONF_DAILY_COVER_CLOSE_ELEVATION,
            CONF_DAILY_COVER_ITEMS,
            CONF_DAILY_COVER_OPEN_TIME_MAP,
        )

        entry = make_mock_entry()
        options = {
            CONF_DAILY_COVER_ITEMS: _cover_items("cover.volets"),
            CONF_DAILY_COVER_OPEN_TIME_MAP: "away:skip",
        }
        if elevation is not None:
            options[CONF_DAILY_COVER_CLOSE_ELEVATION] = elevation
        entry.options = options
        return entry

    def _hass(self):
        """A hass whose sun.sun sets at 21:30 local (19:30 UTC + 2h)."""
        sun = MagicMock()
        sun.attributes = {"next_setting": "2026-07-01T19:30:00+00:00"}
        hass = make_mock_hass()
        hass.states.get.side_effect = lambda eid: sun if eid == "sun.sun" else None
        return hass

    async def _run(self, hass, entry, at_elevation):
        """Compute the schedule with the astral elevation lookup stubbed out."""
        from datetime import timedelta as tdelta

        coordinator = HomeShiftCoordinator(hass, entry)
        with patch("custom_components.homeshift.cover_manager.dt_util") as mock_dt:
            tz_paris = timezone(tdelta(hours=2))
            mock_dt.as_local.side_effect = lambda dt: dt.astimezone(tz_paris)
            # Only the setting sun answers: the morning lookup (heat
            # protection's start on this skip day) is not under test here.
            with patch(
                "custom_components.homeshift.cover_manager.sun_time_at_elevation",
                side_effect=lambda *_args, rising=False: None if rising else at_elevation,
            ) as mock_at_elevation:
                await coordinator._cover_manager.async_compute_daily_schedule(
                        datetime(2026, 7, 1, 0, 5, 0), "away"
                    )
        setting_calls = [call for call in mock_at_elevation.call_args_list if not call.kwargs.get("rising")]
        assert len(setting_calls) == 1
        return coordinator, setting_calls[0]

    async def test_the_close_time_is_when_the_sun_reaches_the_elevation(self):
        from datetime import time as dt_time

        from custom_components.homeshift.const import CLOSE_TRIGGER_ELEVATION

        coordinator, close_call = await self._run(
            self._hass(), self._make_entry(elevation=-4.0), at_elevation=dt_time(21, 52)
        )

        assert coordinator._cover_manager.daily_close_time == "21:52"
        assert coordinator._cover_manager.daily_close_trigger == CLOSE_TRIGGER_ELEVATION
        _hass_arg, elevation, on_date = close_call.args
        assert elevation == -4.0
        assert on_date == date(2026, 7, 1)

    async def test_an_entry_without_the_setting_uses_the_recommended_default(self):
        from datetime import time as dt_time

        from custom_components.homeshift.const import DEFAULT_DAILY_COVER_CLOSE_ELEVATION

        _coordinator, close_call = await self._run(
            self._hass(), self._make_entry(), at_elevation=dt_time(21, 41)
        )

        assert close_call.args[1] == DEFAULT_DAILY_COVER_CLOSE_ELEVATION

    async def test_an_unreachable_elevation_falls_back_to_sunset_and_warns(self, caplog):
        """A threshold the sun never reaches must not leave the covers open all night."""
        from custom_components.homeshift.const import CLOSE_TRIGGER_SUNSET

        with caplog.at_level("WARNING"):
            coordinator, _ = await self._run(
                self._hass(), self._make_entry(elevation=5.0), at_elevation=None
            )

        assert coordinator._cover_manager.daily_close_time == "21:30"
        assert coordinator._cover_manager.daily_close_trigger == CLOSE_TRIGGER_SUNSET
        assert "never reaches" in caplog.text

    async def test_an_unparseable_elevation_uses_the_recommended_default(self):
        """A corrupted value must not crash the nightly close."""
        from datetime import time as dt_time

        from custom_components.homeshift.const import DEFAULT_DAILY_COVER_CLOSE_ELEVATION

        _coordinator, close_call = await self._run(
            self._hass(), self._make_entry(elevation="nonsense"), at_elevation=dt_time(21, 52)
        )

        assert close_call.args[1] == DEFAULT_DAILY_COVER_CLOSE_ELEVATION

    async def test_the_close_timer_follows_the_elevation_time(self):
        """close_datetime — and so the one-shot timer — uses the elevation time."""
        from datetime import time as dt_time

        coordinator, _ = await self._run(
            self._hass(), self._make_entry(elevation=-4.0), at_elevation=dt_time(21, 52)
        )

        close_at = coordinator._cover_manager.close_datetime(datetime(2026, 7, 1, 12, 0, 0))
        assert close_at == datetime(2026, 7, 1, 21, 52, 0)

    async def test_no_sun_entity_leaves_the_close_time_unset(self):
        """Without sun.sun neither the elevation nor the fallback can answer."""
        hass = make_mock_hass()
        hass.states.get.side_effect = lambda _eid: None

        coordinator, _ = await self._run(hass, self._make_entry(), at_elevation=None)

        assert coordinator._cover_manager.daily_close_time is None


class TestDailyCoverOpenOnSunElevation:
    """A mode set to 'sunrise' opens when the rising sun reaches the configured elevation."""

    def _make_entry(self, open_time_map="work:sunrise", elevation=None, earliest="07:10:00"):
        from custom_components.homeshift.const import (
            CONF_DAILY_COVER_ITEMS,
            CONF_DAILY_COVER_OPEN_ELEVATION,
            CONF_DAILY_COVER_OPEN_TIME_MAP,
            CONF_SUNRISE_EARLIEST,
        )

        entry = make_mock_entry()
        options = {
            CONF_DAILY_COVER_ITEMS: _cover_items("cover.volets"),
            CONF_DAILY_COVER_OPEN_TIME_MAP: open_time_map,
            CONF_SUNRISE_EARLIEST: earliest,
        }
        if elevation is not None:
            options[CONF_DAILY_COVER_OPEN_ELEVATION] = elevation
        entry.options = options
        return entry

    async def _run(self, entry, rising_at, sunrise_at=None, day_mode="work"):
        """Compute the schedule with both astral lookups stubbed out.

        The rising lookup answers `rising_at`, the setting one 21:40, and the
        plain sunrise from the location `sunrise_at`. Returns the manager and
        the rising lookup's calls.
        """
        hass = make_mock_hass()
        hass.states.get.side_effect = lambda _eid: None
        manager = HomeShiftCoordinator(hass, entry)._cover_manager
        manager._async_save_state = AsyncMock()
        with (
            patch(
                "custom_components.homeshift.cover_manager.sun_time_at_elevation",
                side_effect=lambda *_args, rising=False: rising_at if rising else time(21, 40),
            ) as mock_at_elevation,
            patch("custom_components.homeshift.cover_manager.sunrise_time", return_value=sunrise_at),
        ):
            await manager.async_compute_daily_schedule(datetime(2026, 7, 1, 0, 5, 0), day_mode)
        rising_calls = [call for call in mock_at_elevation.call_args_list if call.kwargs.get("rising")]
        return manager, rising_calls

    async def test_the_open_time_is_when_the_rising_sun_reaches_the_elevation(self):
        from custom_components.homeshift.const import OPEN_TRIGGER_ELEVATION

        manager, rising_calls = await self._run(self._make_entry(elevation=2.0), rising_at=time(7, 52))

        assert manager.cover_open_time == "07:52"
        assert manager.daily_open_trigger == OPEN_TRIGGER_ELEVATION
        _hass_arg, elevation, on_date = rising_calls[0].args
        assert elevation == 2.0
        assert on_date == date(2026, 7, 1)

    async def test_an_entry_without_the_setting_uses_the_default(self):
        from custom_components.homeshift.const import DEFAULT_DAILY_COVER_OPEN_ELEVATION

        _manager, rising_calls = await self._run(self._make_entry(), rising_at=time(7, 52))

        assert rising_calls[0].args[1] == DEFAULT_DAILY_COVER_OPEN_ELEVATION

    async def test_an_unparseable_elevation_uses_the_default(self):
        from custom_components.homeshift.const import DEFAULT_DAILY_COVER_OPEN_ELEVATION

        _manager, rising_calls = await self._run(self._make_entry(elevation="nonsense"), rising_at=time(7, 52))

        assert rising_calls[0].args[1] == DEFAULT_DAILY_COVER_OPEN_ELEVATION

    async def test_the_not_before_time_still_floors_the_opening(self):
        """Summer: the sun is up at 05:50, the covers wait until 07:10."""
        from custom_components.homeshift.const import OPEN_TRIGGER_EARLIEST

        manager, _ = await self._run(self._make_entry(elevation=2.0), rising_at=time(5, 50))

        assert manager.cover_open_time == "07:10"
        assert manager.daily_open_trigger == OPEN_TRIGGER_EARLIEST

    async def test_an_unreachable_elevation_falls_back_to_sunrise_and_warns(self, caplog):
        """A threshold the sun never reaches must not keep the covers shut all day."""
        from custom_components.homeshift.const import OPEN_TRIGGER_SUNRISE

        with caplog.at_level("WARNING"):
            manager, _ = await self._run(
                self._make_entry(elevation=10.0), rising_at=None, sunrise_at=time(8, 41)
            )

        assert manager.cover_open_time == "08:41"
        assert manager.daily_open_trigger == OPEN_TRIGGER_SUNRISE
        assert "opening at sunrise instead" in caplog.text

    async def test_no_location_and_no_sun_entity_leaves_the_opening_unset(self):
        manager, _ = await self._run(self._make_entry(), rising_at=None, sunrise_at=None)

        assert manager.cover_open_time is None
        assert manager.daily_open_trigger is None

    async def test_a_fixed_time_mode_ignores_the_sun(self):
        from custom_components.homeshift.const import OPEN_TRIGGER_FIXED

        manager, rising_calls = await self._run(
            self._make_entry(open_time_map="home:06:30"), rising_at=time(7, 52), day_mode="home"
        )

        assert manager.cover_open_time == "06:30"
        assert manager.daily_open_trigger == OPEN_TRIGGER_FIXED
        assert rising_calls == []

    async def test_a_skip_day_has_no_trigger_but_heat_protection_follows_the_elevation(self):
        """'skip' stops the opening; heat protection still starts at the morning elevation."""
        manager, _ = await self._run(
            self._make_entry(open_time_map="away:skip"), rising_at=time(7, 52), day_mode="away"
        )

        assert manager.cover_open_time is None
        assert manager.daily_open_trigger is None
        assert manager.heat_window_start == "07:52"


class TestSunTimeAtElevation:
    """sun_time_at_elevation(): the astral lookup behind the elevation trigger."""

    def _hass(self, latitude=48.85, longitude=2.35, time_zone="Europe/Paris"):
        """A hass carrying a real location, which is all the astral lookup reads."""
        hass = make_mock_hass()
        hass.data = {}
        hass.config.latitude = latitude
        hass.config.longitude = longitude
        hass.config.time_zone = time_zone
        hass.config.elevation = 0
        return hass

    def test_a_lower_elevation_gives_a_later_time(self):
        """The sun keeps sinking, so -6° is always reached after -2°."""
        from custom_components.homeshift.cover_manager import sun_time_at_elevation

        hass = self._hass()
        at_two = sun_time_at_elevation(hass, -2, date(2026, 6, 21))
        at_six = sun_time_at_elevation(hass, -6, date(2026, 6, 21))

        assert at_two is not None and at_six is not None
        assert at_two < at_six

    def test_the_time_is_recomputed_for_each_date(self):
        """Twilight moves with the season: the lookup is not a cached constant."""
        from custom_components.homeshift.cover_manager import sun_time_at_elevation

        hass = self._hass()
        june = sun_time_at_elevation(hass, -4, date(2026, 6, 21))
        december = sun_time_at_elevation(hass, -4, date(2026, 12, 21))

        assert june is not None and december is not None
        assert june != december

    def test_returns_none_when_the_sun_never_reaches_the_elevation(self):
        """Polar summer: the sun stays up, so the caller must fall back."""
        from custom_components.homeshift.cover_manager import sun_time_at_elevation

        hass = self._hass(latitude=78.2, longitude=15.6, time_zone="Arctic/Longyearbyen")

        assert sun_time_at_elevation(hass, -4, date(2026, 6, 21)) is None

    def test_the_rising_sun_reaches_a_higher_elevation_later(self):
        """In the morning the sun climbs: -4° comes before +2°, both before noon."""
        from custom_components.homeshift.cover_manager import sun_time_at_elevation

        hass = self._hass()
        dawn = sun_time_at_elevation(hass, -4, date(2026, 6, 21), rising=True)
        risen = sun_time_at_elevation(hass, 2, date(2026, 6, 21), rising=True)

        assert dawn is not None and risen is not None
        assert dawn < risen < time(12, 0)

    def test_the_default_open_elevation_matches_sunrise(self):
        """The default keeps an untouched entry opening when it did: within a few minutes of sunrise."""
        from zoneinfo import ZoneInfo

        from homeassistant.util import dt as dt_util

        from custom_components.homeshift.const import DEFAULT_DAILY_COVER_OPEN_ELEVATION
        from custom_components.homeshift.cover_manager import sun_time_at_elevation, sunrise_time

        previous = dt_util.get_default_time_zone()
        dt_util.set_default_time_zone(ZoneInfo("Europe/Paris"))
        try:
            hass = self._hass()
            for day in (date(2026, 3, 21), date(2026, 6, 21), date(2026, 12, 21)):
                at_default = sun_time_at_elevation(hass, DEFAULT_DAILY_COVER_OPEN_ELEVATION, day, rising=True)
                sunrise = sunrise_time(hass, day)
                gap = datetime.combine(day, sunrise) - datetime.combine(day, at_default)
                assert timedelta(0) <= gap <= timedelta(minutes=3), (day, gap)
        finally:
            dt_util.set_default_time_zone(previous)


# ---------------------------------------------------------------------------
# The covers the evening close had to leave up
# ---------------------------------------------------------------------------

class TestCoversLeftOpenState:
    """The close records which covers it skipped, for the warning entity."""

    def _make_entry(self, items):
        from custom_components.homeshift.const import CONF_DAILY_COVER_ITEMS

        entry = make_mock_entry()
        entry.options = {CONF_DAILY_COVER_ITEMS: items}
        return entry

    def _hass(self, states: dict):
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.side_effect = states_get(states)
        return hass

    def _state(self, value: str):
        state = MagicMock()
        state.state = value
        state.attributes = {}
        return state

    def _manager(self, hass, entry, stored=None):
        """A cover manager whose Store is mocked, so nothing touches the disk."""
        manager = HomeShiftCoordinator(hass, entry)._cover_manager
        store = MagicMock()
        store.async_load = AsyncMock(return_value=stored)
        store.async_save = AsyncMock()
        manager._store = store
        return manager

    async def _close(self, hass, entry, on_day=date(2026, 7, 1)):
        manager = self._manager(hass, entry)
        manager.cover_open_time = "08:30"
        manager.daily_close_time = "21:40"
        manager._daily_opened_date = on_day
        await manager.async_check_daily_schedule(
                datetime(on_day.year, on_day.month, on_day.day, 21, 40, 0)
            )
        return manager

    async def test_a_skipped_cover_is_recorded_with_its_sensor(self):
        """The entity must be able to name both the cover and why."""
        hass = self._hass({"binary_sensor.fenetre_chambre": self._state("on")})
        entry = self._make_entry(
            [{"cover": "cover.chambre", "window_sensor": "binary_sensor.fenetre_chambre"}]
        )

        manager = await self._close(hass, entry)

        assert manager.covers_left_open == {"cover.chambre": "binary_sensor.fenetre_chambre"}
        assert manager.covers_left_open_date == date(2026, 7, 1)

    async def test_only_the_blocked_covers_are_listed(self):
        hass = self._hass(
            {
                "binary_sensor.f1": self._state("on"),
                "binary_sensor.f2": self._state("off"),
            }
        )
        entry = self._make_entry(
            [
                {"cover": "cover.chambre", "window_sensor": "binary_sensor.f1"},
                {"cover": "cover.salon", "window_sensor": "binary_sensor.f2"},
            ]
        )

        manager = await self._close(hass, entry)

        assert list(manager.covers_left_open) == ["cover.chambre"]

    async def test_a_clean_close_records_nothing(self):
        hass = self._hass({"binary_sensor.f1": self._state("off")})
        entry = self._make_entry([{"cover": "cover.chambre", "window_sensor": "binary_sensor.f1"}])

        manager = await self._close(hass, entry)

        assert manager.covers_left_open == {}
        assert manager.covers_left_open_date == date(2026, 7, 1)

    async def test_an_unavailable_sensor_is_not_a_left_open_cover(self):
        """That cover was closed anyway, so it is not left up."""
        hass = self._hass({"binary_sensor.f1": self._state("unavailable")})
        entry = self._make_entry([{"cover": "cover.chambre", "window_sensor": "binary_sensor.f1"}])

        manager = await self._close(hass, entry)

        assert manager.covers_left_open == {}

    async def test_a_my_position_cover_is_not_left_open(self):
        """It was sent to its favourite position, which counts as handled."""
        hass = self._hass({})
        entry = self._make_entry(
            [{"cover": "cover.salon", "window_sensor": "", "my_button": "button.my_salon"}]
        )

        manager = await self._close(hass, entry)

        assert manager.covers_left_open == {}

    async def test_the_list_is_persisted(self):
        hass = self._hass({"binary_sensor.f1": self._state("on")})
        entry = self._make_entry([{"cover": "cover.chambre", "window_sensor": "binary_sensor.f1"}])

        manager = await self._close(hass, entry)
        saved = manager._store.async_save.call_args.args[0]

        assert saved["covers_left_open"] == {"cover.chambre": "binary_sensor.f1"}
        assert saved["covers_left_open_date"] == "2026-07-01"

    async def test_the_list_is_restored_after_a_restart(self):
        """A reboot the same evening must not silence the warning."""
        manager = self._manager(
            make_mock_hass(),
            self._make_entry([]),
            stored={
                "covers_left_open": {"cover.chambre": "binary_sensor.f1"},
                "covers_left_open_date": "2026-07-01",
            },
        )

        await manager.async_restore_state()

        assert manager.covers_left_open == {"cover.chambre": "binary_sensor.f1"}
        assert manager.covers_left_open_date == date(2026, 7, 1)

    async def test_a_corrupted_stored_list_is_ignored(self):
        manager = self._manager(
            make_mock_hass(), self._make_entry([]), stored={"covers_left_open": "junk"}
        )

        await manager.async_restore_state()

        assert manager.covers_left_open == {}

    async def _compute(self, manager, on_day):
        sun = MagicMock()
        sun.attributes = {"next_setting": "2026-07-01T19:30:00+00:00"}
        manager._hass.states.get.side_effect = lambda eid: sun if eid == "sun.sun" else None
        await manager.async_compute_daily_schedule(
                datetime(on_day.year, on_day.month, on_day.day, 0, 5, 0), "home"
            )

    async def test_a_new_day_clears_the_warning(self):
        hass = self._hass({"binary_sensor.f1": self._state("on")})
        entry = self._make_entry([{"cover": "cover.chambre", "window_sensor": "binary_sensor.f1"}])
        manager = await self._close(hass, entry)

        await self._compute(manager, date(2026, 7, 2))

        assert manager.covers_left_open == {}
        assert manager.covers_left_open_date is None

    async def test_a_same_day_recompute_keeps_the_warning(self):
        """A restart re-runs the compute for today; the warning must survive it."""
        hass = self._hass({"binary_sensor.f1": self._state("on")})
        entry = self._make_entry([{"cover": "cover.chambre", "window_sensor": "binary_sensor.f1"}])
        manager = await self._close(hass, entry)
        manager._schedule_computed_date = date(2026, 7, 1)

        await self._compute(manager, date(2026, 7, 1))

        assert manager.covers_left_open == {"cover.chambre": "binary_sensor.f1"}

    async def test_the_entities_are_refreshed_right_after_a_timer_close(self):
        """The timers fire between polls — the warning must not wait for one."""
        hass = self._hass({})
        coordinator = HomeShiftCoordinator(hass, self._make_entry([]))
        coordinator.async_update_listeners = MagicMock()

        await coordinator._async_run_cover_checks()

        coordinator.async_update_listeners.assert_called_once()


# ---------------------------------------------------------------------------
# Closing a cover once the window that held it up is shut
# ---------------------------------------------------------------------------

class TestCloseWhenTheWindowShuts:
    """A cover left up by the evening close follows its window, when enabled."""

    COVER = "cover.chambre"
    SENSOR = "binary_sensor.fenetre_chambre"

    def _state(self, value: str):
        state = MagicMock()
        state.state = value
        state.attributes = {}
        return state

    def _manager(self, *, enabled=True, my_button="", stored=None):
        from custom_components.homeshift.const import (
            CONF_CLOSE_WHEN_WINDOW_SHUTS,
            CONF_DAILY_COVER_ITEMS,
        )

        self.states = {self.SENSOR: self._state("on"), self.COVER: self._state("open")}
        hass = make_mock_hass()
        hass.services.async_call = AsyncMock()
        hass.states.get.side_effect = states_get(self.states)
        entry = make_mock_entry()
        entry.options = {
            CONF_DAILY_COVER_ITEMS: [{"cover": self.COVER, "window_sensor": self.SENSOR, "my_button": my_button}],
            CONF_CLOSE_WHEN_WINDOW_SHUTS: enabled,
        }
        manager = HomeShiftCoordinator(hass, entry)._cover_manager
        store = MagicMock()
        store.async_load = AsyncMock(return_value=stored)
        store.async_save = AsyncMock()
        manager._store = store
        manager.cover_open_time = "08:30"
        manager.daily_close_time = "21:40"
        return manager

    async def _evening_close(self, manager):
        manager._daily_opened_date = date(2026, 7, 1)
        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 21, 40))
        manager._hass.services.async_call.reset_mock()

    def _shut_window(self):
        self.states[self.SENSOR] = self._state("off")

    async def test_the_cover_closes_when_its_window_shuts(self):
        manager = self._manager()
        await self._evening_close(manager)
        assert manager.covers_left_open == {self.COVER: self.SENSOR}

        self._shut_window()
        changed = await manager.async_close_behind_shut_windows(datetime(2026, 7, 1, 22, 15))

        assert changed is True
        manager._hass.services.async_call.assert_awaited_once_with(
            "cover", "close_cover", {"entity_id": [self.COVER]}, blocking=True
        )
        assert manager.covers_left_open == {}
        assert manager._waiting_for_window == {}

    async def test_nothing_happens_when_the_option_is_off(self):
        manager = self._manager(enabled=False)
        await self._evening_close(manager)

        self._shut_window()
        changed = await manager.async_close_behind_shut_windows(datetime(2026, 7, 1, 22, 15))

        assert changed is False
        manager._hass.services.async_call.assert_not_awaited()
        assert manager.covers_left_open == {self.COVER: self.SENSOR}

    async def test_a_my_position_cover_goes_to_its_position(self):
        manager = self._manager(my_button="button.my_chambre")
        await self._evening_close(manager)

        self._shut_window()
        await manager.async_close_behind_shut_windows(datetime(2026, 7, 1, 22, 15))

        manager._hass.services.async_call.assert_awaited_once_with(
            "button", "press", {"entity_id": "button.my_chambre"}, blocking=True
        )

    async def test_a_window_still_open_keeps_the_cover_waiting(self):
        manager = self._manager()
        await self._evening_close(manager)

        await manager.async_close_behind_shut_windows(datetime(2026, 7, 1, 22, 15))

        manager._hass.services.async_call.assert_not_awaited()
        assert manager._waiting_for_window == {self.COVER: self.SENSOR}

    async def test_an_unavailable_sensor_establishes_nothing(self):
        manager = self._manager()
        await self._evening_close(manager)

        self.states[self.SENSOR] = self._state("unavailable")
        await manager.async_close_behind_shut_windows(datetime(2026, 7, 1, 22, 15))

        manager._hass.services.async_call.assert_not_awaited()
        assert manager._waiting_for_window == {self.COVER: self.SENSOR}

    async def test_a_window_shut_after_midnight_still_closes_the_cover(self):
        """The night does not end at midnight: the times are still yesterday's."""
        manager = self._manager()
        await self._evening_close(manager)

        self._shut_window()
        await manager.async_close_behind_shut_windows(datetime(2026, 7, 2, 1, 30))

        manager._hass.services.async_call.assert_awaited_once()

    async def test_a_window_shut_in_the_daytime_does_nothing(self):
        """A skip day never opens the covers, so nothing cleared the wait."""
        manager = self._manager()
        await self._evening_close(manager)
        manager.cover_open_time = None
        manager._heat_window_fallback = "06:30"

        self._shut_window()
        await manager.async_close_behind_shut_windows(datetime(2026, 7, 2, 14, 0))

        manager._hass.services.async_call.assert_not_awaited()

    async def test_the_morning_open_ends_the_wait(self):
        manager = self._manager()
        await self._evening_close(manager)

        await manager.async_check_daily_schedule(datetime(2026, 7, 2, 8, 30))

        assert manager._waiting_for_window == {}

    async def test_an_inhibited_cover_keeps_waiting(self):
        manager = self._manager()
        await self._evening_close(manager)
        manager._inhibited = {self.COVER: None}

        self._shut_window()
        await manager.async_close_behind_shut_windows(datetime(2026, 7, 1, 22, 15))

        manager._hass.services.async_call.assert_not_awaited()
        assert manager._waiting_for_window == {self.COVER: self.SENSOR}

    async def test_a_cover_lowered_by_hand_stops_waiting(self):
        manager = self._manager()
        await self._evening_close(manager)

        self._shut_window()
        self.states[self.COVER] = self._state("closed")
        changed = await manager.async_close_behind_shut_windows(datetime(2026, 7, 1, 22, 15))

        assert changed is True
        manager._hass.services.async_call.assert_not_awaited()
        assert manager.covers_left_open == {}

    async def test_the_poll_catches_up_a_window_shut_during_a_restart(self):
        manager = self._manager(stored={"waiting_for_window": {self.COVER: self.SENSOR}})
        await manager.async_restore_state()
        manager._daily_opened_date = date(2026, 7, 1)
        manager._daily_closed_date = date(2026, 7, 1)

        self._shut_window()
        await manager.async_check_daily_schedule(datetime(2026, 7, 1, 23, 0))

        manager._hass.services.async_call.assert_awaited_once_with(
            "cover", "close_cover", {"entity_id": [self.COVER]}, blocking=True
        )

    async def test_the_wait_is_persisted(self):
        manager = self._manager()
        await self._evening_close(manager)

        saved = manager._store.async_save.call_args.args[0]

        assert saved["waiting_for_window"] == {self.COVER: self.SENSOR}

    def test_the_window_sensors_are_listened_to_only_when_enabled(self):
        from custom_components.homeshift import cover_manager as module

        for enabled, expected in ((True, [[self.SENSOR]]), (False, [])):
            manager = self._manager(enabled=enabled)
            with patch.object(module, "async_track_state_change_event", return_value=MagicMock()) as track:
                manager.async_setup_listeners()
            listened = [call.args[1] for call in track.call_args_list if call.args[1] != [self.COVER]]
            assert listened == expected, enabled

    async def test_a_window_shutting_closes_the_cover_and_refreshes_the_entities(self):
        from custom_components.homeshift import cover_manager as module

        manager = self._manager()
        await self._evening_close(manager)
        on_change = MagicMock()
        tasks = []
        manager._entry.async_create_background_task = lambda _hass, coro, _name: tasks.append(coro)
        with patch.object(module, "async_track_state_change_event", return_value=MagicMock()) as track:
            manager.async_setup_listeners(on_change=on_change)
        [listener] = [call.args[2] for call in track.call_args_list if call.args[1] == [self.SENSOR]]

        self._shut_window()
        with patch.object(module.dt_util, "now", return_value=datetime(2026, 7, 1, 22, 15)):
            listener(MagicMock(data={"new_state": self.states[self.SENSOR]}))
            await tasks[0]

        manager._hass.services.async_call.assert_awaited_once()
        on_change.assert_called_once()

    async def test_an_upgrade_after_a_blocked_close_keeps_the_cover_waiting(self):
        """State saved by a version without the wait: last evening's left-open covers wait."""
        manager = self._manager(
            stored={
                "daily_opened_date": "2026-07-01",
                "daily_closed_date": "2026-07-01",
                "covers_left_open": {self.COVER: self.SENSOR},
                "covers_left_open_date": "2026-07-01",
            }
        )

        await manager.async_restore_state()

        assert manager.waiting_for_window == {self.COVER: self.SENSOR}

    async def test_an_upgrade_after_the_morning_open_waits_for_nothing(self):
        manager = self._manager(
            stored={
                "daily_opened_date": "2026-07-02",
                "daily_closed_date": "2026-07-01",
                "covers_left_open": {self.COVER: self.SENSOR},
            }
        )

        await manager.async_restore_state()

        assert manager.waiting_for_window == {}

    async def test_a_stored_empty_wait_is_not_reseeded(self):
        """The wait was kept, and emptied: the left-open list must not refill it."""
        manager = self._manager(
            stored={
                "daily_closed_date": "2026-07-01",
                "covers_left_open": {self.COVER: self.SENSOR},
                "waiting_for_window": {},
            }
        )

        await manager.async_restore_state()

        assert manager.waiting_for_window == {}

    async def test_the_evening_close_logs_the_wait(self, caplog):
        import logging

        manager = self._manager()
        with caplog.at_level(logging.INFO, logger="custom_components.homeshift.cover_manager"):
            await self._evening_close(manager)

        assert "will close once window sensor 'binary_sensor.fenetre_chambre'" in caplog.text


class TestSunriseFromTheLocation:
    """The 'sunrise' open time comes from the location, not from sun.sun."""

    @pytest.fixture(autouse=True)
    def _paris_time_zone(self):
        """Local time is Home Assistant's time zone: Paris here, like the location."""
        from zoneinfo import ZoneInfo

        from homeassistant.util import dt as dt_util

        previous = dt_util.get_default_time_zone()
        dt_util.set_default_time_zone(ZoneInfo("Europe/Paris"))
        yield
        dt_util.set_default_time_zone(previous)

    def _hass(self, sun_rising: str | None = None):
        hass = TestSunTimeAtElevation._hass(None)
        sun_state = MagicMock()
        sun_state.attributes = {"next_rising": sun_rising} if sun_rising else {}
        hass.states.get.side_effect = lambda eid: sun_state if eid == "sun.sun" else None
        return hass

    def test_sunrise_is_computed_for_the_given_day(self):
        from custom_components.homeshift.cover_manager import sunrise_time

        winter = sunrise_time(self._hass(), date(2026, 12, 21))
        summer = sunrise_time(self._hass(), date(2026, 6, 21))
        assert winter is not None and summer is not None
        # Paris: about 08:40 in December, 05:47 in June (local time).
        assert time(8, 30) < winter < time(8, 50)
        assert time(5, 40) < summer < time(5, 55)

    async def test_the_open_time_does_not_need_sun_sun(self):
        """sun.sun not there yet (startup): the opening time is still known."""
        from custom_components.homeshift.const import (
            CONF_DAILY_COVER_ITEMS,
            CONF_DAILY_COVER_OPEN_TIME_MAP,
            CONF_SUNRISE_EARLIEST,
        )

        hass = self._hass()
        hass.states.get.side_effect = lambda _eid: None
        entry = make_mock_entry()
        entry.options = {
            CONF_DAILY_COVER_ITEMS: _cover_items("cover.volets"),
            CONF_DAILY_COVER_OPEN_TIME_MAP: "work:sunrise",
            CONF_SUNRISE_EARLIEST: "07:00:00",
        }
        manager = HomeShiftCoordinator(hass, entry)._cover_manager
        manager._async_save_state = AsyncMock()

        await manager.async_compute_daily_schedule(datetime(2026, 12, 21, 0, 5), "work")

        assert manager.cover_open_time is not None
        assert "08:30" < manager.cover_open_time < "08:50"

    def test_sun_sun_is_the_fallback_when_the_location_is_unusable(self):
        from custom_components.homeshift.cover_manager import sunrise_time

        hass = make_mock_hass()
        hass.config.latitude = None  # no usable location
        assert sunrise_time(hass, date(2026, 7, 1)) is None
