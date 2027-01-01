"""Number platform for HomeShift integration — override duration."""
from __future__ import annotations

import logging

from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN, NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import NUMBER_OVERRIDE_DURATION, NUMBER_EARLY_SWITCH
from .coordinator import HomeShiftConfigEntry, HomeShiftCoordinator
from .entity import setup_entity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HomeShiftConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up HomeShift number entities."""
    coordinator: HomeShiftCoordinator = entry.runtime_data
    async_add_entities([
        HomeShiftOverrideDurationNumber(coordinator, entry),
        HomeShiftEarlySwitchNumber(coordinator, entry),
    ])


class HomeShiftOverrideDurationNumber(NumberEntity, RestoreEntity):
    """Number entity controlling the manual override duration.

    When set to a value > 0, any manual day-mode change will block automatic
    calendar-driven updates for that many minutes.  Setting it to 0 disables
    the override mechanism entirely.
    """

    _attr_native_min_value = 0
    _attr_native_max_value = 1440  # 24 h maximum
    _attr_native_step = 5
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:timer-lock-outline"

    def __init__(self, coordinator: HomeShiftCoordinator, entry: ConfigEntry) -> None:
        """Initialize the number entity."""
        self._coordinator = coordinator
        self._entry = entry
        setup_entity(self, entry, NUMBER_DOMAIN, NUMBER_OVERRIDE_DURATION)
        self._attr_native_value = float(coordinator.override_duration_minutes)

    async def async_added_to_hass(self) -> None:
        """Restore the previous run's value, when the coordinator did not store it itself."""
        await super().async_added_to_hass()
        if self._coordinator.durations_restored:
            return
        last_state = await self.async_get_last_state()
        if last_state is not None:
            try:
                restored = int(float(last_state.state))
                self._attr_native_value = float(restored)
                self._coordinator.set_override_duration_minutes(restored)
                _LOGGER.debug(
                    "Override duration restored to %d min from previous state",
                    restored,
                )
            except (ValueError, TypeError):
                pass

    @property
    def native_value(self) -> float:
        """Return the current override duration in minutes."""
        return float(self._coordinator.override_duration_minutes)

    def set_native_value(self, value: float) -> None:
        """Set the override duration (sync stub — async_set_native_value is used)."""
        raise NotImplementedError

    async def async_set_native_value(self, value: float) -> None:
        """Update the override duration."""
        minutes = int(value)
        self._coordinator.set_override_duration_minutes(minutes)
        await self._coordinator.async_save_durations()
        self._attr_native_value = float(minutes)
        self.async_write_ha_state()


class HomeShiftEarlySwitchNumber(NumberEntity, RestoreEntity):
    """Number entity controlling the early-switch advance time in minutes.

    When set to a value > 0, the coordinator will pre-activate a timed (non-all-day)
    calendar event that many minutes before its scheduled start.  All-day events are
    never affected by this setting.
    """

    _attr_native_min_value = 0
    _attr_native_max_value = 480  # 8 h maximum
    _attr_native_step = 5
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:clock-fast"

    def __init__(self, coordinator: HomeShiftCoordinator, entry: ConfigEntry) -> None:
        """Initialize the number entity."""
        self._coordinator = coordinator
        self._entry = entry
        setup_entity(self, entry, NUMBER_DOMAIN, NUMBER_EARLY_SWITCH)
        self._attr_native_value = float(coordinator.early_switch_minutes)

    async def async_added_to_hass(self) -> None:
        """Restore the previous run's value, when the coordinator did not store it itself."""
        await super().async_added_to_hass()
        if self._coordinator.durations_restored:
            return
        last_state = await self.async_get_last_state()
        if last_state is not None:
            try:
                restored = int(float(last_state.state))
                self._attr_native_value = float(restored)
                self._coordinator.set_early_switch_minutes(restored)
                _LOGGER.debug(
                    "Early switch duration restored to %d min from previous state",
                    restored,
                )
            except (ValueError, TypeError):
                pass

    @property
    def native_value(self) -> float:
        """Return the current early switch duration in minutes."""
        return float(self._coordinator.early_switch_minutes)

    def set_native_value(self, value: float) -> None:
        """Set the early switch duration (sync stub — async_set_native_value is used)."""
        raise NotImplementedError

    async def async_set_native_value(self, value: float) -> None:
        """Update the early switch duration and immediately refresh next_mode_at."""
        minutes = int(value)
        self._coordinator.set_early_switch_minutes(minutes)
        await self._coordinator.async_save_durations()
        self._attr_native_value = float(minutes)
        self.async_write_ha_state()
        await self._coordinator.async_request_refresh()
