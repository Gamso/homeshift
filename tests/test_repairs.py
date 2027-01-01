"""The repair about Scheduler schedules acting on a climate, against a real hass."""
from __future__ import annotations

from pytest_homeassistant.common import async_mock_service

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.homeshift.const import DOMAIN

from .test_integration import make_entry, setup_entry

CLIMATE_SCHEDULE = {"actions": [{"service": "climate.set_temperature"}]}


def _climate_repair(hass: HomeAssistant) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, "scheduler_climates")


async def test_the_climate_schedules_repair_follows_the_configuration(hass: HomeAssistant) -> None:
    """Raised as soon as the entry is set up, cleared once the schedule is off the list."""
    async_mock_service(hass, "switch", "turn_on")
    async_mock_service(hass, "switch", "turn_off")
    hass.states.async_set("switch.heating", "on", CLIMATE_SCHEDULE)
    entry = make_entry(options={"schedulers_per_mode": {"work": ["switch.heating"]}})
    await setup_entry(hass, entry)
    repair = _climate_repair(hass)
    assert repair is not None
    assert repair.translation_placeholders == {"schedules": "switch.heating"}

    hass.config_entries.async_update_entry(entry, options={"schedulers_per_mode": {"work": []}})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _climate_repair(hass) is None


async def test_an_ignored_repair_stays_ignored_while_the_schedule_is_unavailable(hass: HomeAssistant) -> None:
    async_mock_service(hass, "switch", "turn_on")
    async_mock_service(hass, "switch", "turn_off")
    hass.states.async_set("switch.heating", "on", CLIMATE_SCHEDULE)
    entry = make_entry(options={"schedulers_per_mode": {"work": ["switch.heating"]}})
    await setup_entry(hass, entry)
    ir.async_ignore_issue(hass, DOMAIN, "scheduler_climates", True)

    hass.states.async_set("switch.heating", "unavailable")
    await entry.runtime_data.async_refresh()
    assert _climate_repair(hass).dismissed_version is not None

    # Same thing when the integration loads before the schedule is back.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _climate_repair(hass).dismissed_version is not None
    hass.states.async_set("switch.heating", "on", CLIMATE_SCHEDULE)
    await entry.runtime_data.async_refresh()
    assert _climate_repair(hass).dismissed_version is not None
