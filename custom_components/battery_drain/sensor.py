"""Sensor platform for the Battery Drain integration."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event

from .const import CONF_NAME, CONF_SOURCE_ENTITY, DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Battery Drain sensor from a config entry."""
    source_entity = entry.data[CONF_SOURCE_ENTITY]
    name = entry.data[CONF_NAME]

    async_add_entities([BatteryDrainSensor(entry, name, source_entity)])


class BatteryDrainSensor(SensorEntity):
    """A sensor that mirrors the value of a source battery sensor."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self, entry: ConfigEntry, name: str, source_entity: str
    ) -> None:
        """Initialize the sensor."""
        self._source_entity = source_entity
        self._attr_name = "Output"
        self._attr_unique_id = f"{entry.entry_id}_output"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=name,
            manufacturer="Battery Drain",
            model="Battery Drain instance",
        )

    async def async_added_to_hass(self) -> None:
        """Register callbacks and set the initial state."""
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._source_entity], self._async_source_changed
            )
        )
        self._update_from_source()

    @callback
    def _async_source_changed(self, event: Event[EventStateChangedData]) -> None:
        """Handle source entity state changes."""
        self._update_from_source()
        self.async_write_ha_state()

    @callback
    def _update_from_source(self) -> None:
        """Copy the source entity state into this sensor."""
        source_state = self.hass.states.get(self._source_entity)

        if source_state is None or source_state.state in (
            STATE_UNKNOWN,
            STATE_UNAVAILABLE,
        ):
            self._attr_native_value = None
            self._attr_available = source_state is not None
            return

        self._attr_available = True
        self._attr_native_value = source_state.state
