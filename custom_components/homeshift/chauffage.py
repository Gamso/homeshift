"""The link with ha-chauffage, which schedules the climates.

ha-chauffage (https://github.com/armellarcier/ha-chauffage) holds one week per
thermostat in each of its schedules, and runs one schedule at a time for the
whole house. HomeShift picks that schedule from the day mode and the thermostat
mode (`chauffage.activate_schedule`). In the Off thermostat mode, it pauses
the thermostats instead: their *Control* switch off, then the climates off.
Leaving Off resumes the thermostats HomeShift paused, and ha-chauffage puts
each one on its slot at once.

Nothing here imports ha-chauffage: it is reached through its services and the
entity registry only, so HomeShift runs without it.
"""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

_LOGGER = logging.getLogger(__name__)

CHAUFFAGE_DOMAIN = "chauffage"
# The unique id of a thermostat's Control switch ends with this key, after the climate's id
CONTROL_SUFFIX = "_control"

# Climate services a Scheduler schedule may call. A schedule calling one of
# them competes with ha-chauffage, so HomeShift leaves it alone; a schedule
# that only moves the vanes or the fan does not.
CLIMATE_DRIVING_SERVICES = frozenset(
    {
        "climate.set_temperature",
        "climate.set_hvac_mode",
        "climate.set_preset_mode",
        "climate.turn_on",
        "climate.turn_off",
        "climate.toggle",
    }
)


def chauffage_loaded(hass: HomeAssistant) -> bool:
    """Return True when ha-chauffage is set up (its services are registered)."""
    return hass.services.has_service(CHAUFFAGE_DOMAIN, "activate_schedule")


async def async_get_schedules(hass: HomeAssistant) -> dict[str, Any] | None:
    """Return ha-chauffage's schedules (`chauffage.get_schedules`), or None without it.

    The answer holds `schedules` (each with `id`, `name`, `entity_id`),
    `active_schedule`, `rules_choice` and `default_schedule`.
    """
    if not hass.services.has_service(CHAUFFAGE_DOMAIN, "get_schedules"):
        return None
    try:
        response = await hass.services.async_call(
            CHAUFFAGE_DOMAIN, "get_schedules", {}, blocking=True, return_response=True
        )
    except (HomeAssistantError, vol.Invalid) as err:
        _LOGGER.warning("chauffage.get_schedules failed: %s", err)
        return None
    return response if isinstance(response, dict) else None


def control_switches(hass: HomeAssistant) -> dict[str, str]:
    """Return the Control switch of each thermostat ha-chauffage schedules, by climate.

    ha-chauffage builds the switch's unique id as `<entry_id>_<climate>_control`.
    """
    found: dict[str, str] = {}
    for entry in er.async_get(hass).entities.values():
        if entry.platform != CHAUFFAGE_DOMAIN or entry.domain != "switch":
            continue
        unique_id = str(entry.unique_id)
        start = unique_id.find("_climate.")
        if start < 0 or not unique_id.endswith(CONTROL_SUFFIX):
            continue
        found[unique_id[start + 1 : -len(CONTROL_SUFFIX)]] = entry.entity_id
    return found


def drives_climate(state: Any) -> bool:
    """Return True when a Scheduler schedule sets a climate's temperature, preset or HVAC mode."""
    for action in state.attributes.get("actions") or []:
        if not isinstance(action, dict):
            continue
        service = action.get("service") or action.get("action")
        if service in CLIMATE_DRIVING_SERVICES:
            return True
    return False
