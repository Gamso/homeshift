"""Simulated climates: a reversible heat pump with vanes (Salon) and two heaters.

Each one keeps what it is told (HVAC mode, setpoint, fan, vanes) and its
room temperature drifts a tenth of a degree a minute towards the setpoint
while it heats or cools, so that a schedule shows on the history.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

ROOMS = (
    # unique id, name, reversible heat pump with vanes
    ("sim_salon", "Salon", True),
    ("sim_bureau", "Bureau", False),
    ("sim_chambre", "Chambre", False),
)


async def async_setup_platform(
    hass: HomeAssistant, _config: dict, async_add_entities: AddEntitiesCallback, _discovery_info=None
) -> None:
    entities = [SimClimate(unique_id, name, reversible) for unique_id, name, reversible in ROOMS]
    async_add_entities(entities)

    async def drift(_now) -> None:
        for entity in entities:
            entity.drift()

    async_track_time_interval(hass, drift, timedelta(minutes=1))


class SimClimate(ClimateEntity):
    """A room's climate, kept in memory."""

    _attr_should_poll = False
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_min_temp = 7
    _attr_max_temp = 30

    def __init__(self, unique_id: str, name: str, reversible: bool) -> None:
        self._attr_unique_id = unique_id
        self._attr_name = name
        self._attr_hvac_mode = HVACMode.HEAT
        self._attr_native_target_temperature = 19.0
        self._attr_native_current_temperature = 19.5
        features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
        if reversible:
            self._attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.FAN_ONLY]
            self._attr_fan_modes = ["auto", "low", "medium", "high"]
            self._attr_fan_mode = "auto"
            self._attr_swing_modes = ["Auto", "Highest", "Middle", "Lowest", "Swing"]
            self._attr_swing_mode = "Auto"
            self._attr_swing_horizontal_modes = ["Auto", "Maximum Left", "Middle", "Maximum Right", "Swing"]
            self._attr_swing_horizontal_mode = "Auto"
            features |= (
                ClimateEntityFeature.FAN_MODE
                | ClimateEntityFeature.SWING_MODE
                | ClimateEntityFeature.SWING_HORIZONTAL_MODE
            )
        else:
            self._attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
        self._attr_supported_features = features

    def drift(self) -> None:
        """Move the room temperature a step towards the setpoint while running."""
        current, target = self._attr_native_current_temperature, self._attr_native_target_temperature
        if self._attr_hvac_mode == HVACMode.HEAT and current < target:
            self._attr_native_current_temperature = round(min(target, current + 0.1), 1)
        elif self._attr_hvac_mode == HVACMode.COOL and current > target:
            self._attr_native_current_temperature = round(max(target, current - 0.1), 1)
        elif self._attr_hvac_mode == HVACMode.OFF and current > 16:
            self._attr_native_current_temperature = round(current - 0.05, 2)
        else:
            return
        self.async_write_ha_state()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        self._attr_hvac_mode = hvac_mode
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (hvac_mode := kwargs.get("hvac_mode")) is not None:
            self._attr_hvac_mode = hvac_mode
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is not None:
            self._attr_native_target_temperature = float(temperature)
        self.async_write_ha_state()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        self._attr_fan_mode = fan_mode
        self.async_write_ha_state()

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        self._attr_swing_mode = swing_mode
        self.async_write_ha_state()

    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode: str) -> None:
        self._attr_swing_horizontal_mode = swing_horizontal_mode
        self.async_write_ha_state()

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)
