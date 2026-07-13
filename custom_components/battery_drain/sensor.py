"""Sensor platform for the Battery Drain integration."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from homeassistant.components.recorder import get_instance, history
from homeassistant.components.recorder.statistics import (
    StatisticData,
    StatisticMetaData,
    async_import_statistics,
    statistics_during_period,
)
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
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .const import (
    CONF_NAME,
    CONF_SOURCE_ENTITY,
    CONF_WINDOW_HOURS,
    DEFAULT_WINDOW_HOURS,
    DOMAIN,
)

# How often the drain rate is recomputed from history.
UPDATE_INTERVAL = timedelta(minutes=5)

_LOGGER = logging.getLogger(__name__)

# How far back statistics are backfilled from the source entity.
BACKFILL_MAX_AGE = timedelta(days=365)

try:  # HA 2025.4+ uses mean_type instead of has_mean
    from homeassistant.components.recorder.models import StatisticMeanType

    _MEAN_METADATA = {"mean_type": StatisticMeanType.ARITHMETIC}
except ImportError:  # older Home Assistant versions
    _MEAN_METADATA = {"has_mean": True}


def _device_info(entry: ConfigEntry, name: str) -> DeviceInfo:
    """Build the shared device info for a Battery Drain instance."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=name,
        manufacturer="Battery Drain",
        model="Battery Drain instance",
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Battery Drain sensors from a config entry."""
    source_entity = entry.data[CONF_SOURCE_ENTITY]
    name = entry.data[CONF_NAME]
    window_hours = int(entry.data.get(CONF_WINDOW_HOURS, DEFAULT_WINDOW_HOURS))

    async_add_entities(
        [
            BatteryDrainSensor(entry, name, source_entity),
            BatteryDrainRateSensor(entry, name, source_entity, window_hours),
            BatteryDrainRateSmoothedSensor(entry, name, source_entity, window_hours),
            BatteryDrainDurationSensor(entry, name, source_entity, window_hours),
        ]
    )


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
        self._attr_name = "Battery level"
        self._attr_unique_id = f"{entry.entry_id}_output"
        self._attr_device_info = _device_info(entry, name)

    async def async_added_to_hass(self) -> None:
        """Register callbacks and set the initial state."""
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._source_entity], self._async_source_changed
            )
        )
        self._update_from_source()
        self.hass.async_create_task(self._async_backfill_statistics())

    async def _async_backfill_statistics(self) -> None:
        """Backfill this sensor's long-term statistics from the source entity.

        Imports the source's hourly statistics (mean/min/max) so this sensor
        shows historical data from before the instance was created.
        """
        start_time = dt_util.utcnow() - BACKFILL_MAX_AGE

        stats = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            start_time,
            None,
            {self._source_entity},
            "hour",
            None,
            {"mean", "min", "max"},
        )
        rows = stats.get(self._source_entity)
        if not rows:
            _LOGGER.warning(
                "No long-term statistics found for %s; cannot backfill %s",
                self._source_entity,
                self.entity_id,
            )
            return

        metadata = StatisticMetaData(
            has_sum=False,
            name=None,
            source="recorder",
            statistic_id=self.entity_id,
            unit_of_measurement=PERCENTAGE,
            unit_class="unitless",
            **_MEAN_METADATA,
        )
        statistic_data = [
            StatisticData(
                start=dt_util.utc_from_timestamp(row["start"]),
                mean=row.get("mean"),
                min=row.get("min"),
                max=row.get("max"),
            )
            for row in rows
        ]
        async_import_statistics(self.hass, metadata, statistic_data)
        _LOGGER.debug(
            "Backfilled %d statistics rows for %s from %s",
            len(statistic_data),
            self.entity_id,
            self._source_entity,
        )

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


class BatteryDrainRateSensor(SensorEntity):
    """A sensor that computes the drain rate (%/h) from history."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "%/h"
    _attr_icon = "mdi:battery-arrow-down"
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        entry: ConfigEntry,
        name: str,
        source_entity: str,
        window_hours: int,
    ) -> None:
        """Initialize the drain rate sensor."""
        self._source_entity = source_entity
        self._window_hours = window_hours
        self._attr_name = "Drain rate"
        self._attr_unique_id = f"{entry.entry_id}_drain_rate"
        self._attr_device_info = _device_info(entry, name)
        self._attr_extra_state_attributes = {
            "source_entity": source_entity,
            "window_hours": window_hours,
        }

    async def async_added_to_hass(self) -> None:
        """Register periodic recomputation and source-change updates."""
        self.async_on_remove(
            async_track_time_interval(
                self.hass, self._async_recompute, UPDATE_INTERVAL
            )
        )
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._source_entity], self._async_source_changed
            )
        )
        await self._async_update_drain_rate()
        self.hass.async_create_task(self._async_backfill_statistics())

    async def _async_backfill_statistics(self) -> None:
        """Backfill this sensor's long-term statistics from source history.

        Recomputes the windowed drain rate for each past hour using the
        source entity's hourly statistics, so this sensor shows historical
        drain rates from before the instance was created.
        """
        window = timedelta(hours=self._window_hours)
        start_time = dt_util.utcnow() - BACKFILL_MAX_AGE - window

        stats = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            start_time,
            None,
            {self._source_entity},
            "hour",
            None,
            {"mean"},
        )
        rows = stats.get(self._source_entity)
        if not rows:
            _LOGGER.warning(
                "No long-term statistics found for %s; cannot backfill %s",
                self._source_entity,
                self.entity_id,
            )
            return

        # (epoch_seconds, mean_value) points of the source battery level.
        points: list[tuple[float, float]] = [
            (row["start"], row["mean"])
            for row in rows
            if row.get("mean") is not None
        ]
        if len(points) < 2:
            return

        window_seconds = window.total_seconds()
        statistic_data: list[StatisticData] = []
        left = 0
        for right, (hour_ts, _) in enumerate(points):
            # Slide the window: keep points within [hour_ts - window, hour_ts].
            while points[left][0] < hour_ts - window_seconds:
                left += 1
            rate = self._compute_rate(points[left : right + 1])
            if rate is None:
                continue
            statistic_data.append(
                StatisticData(
                    start=dt_util.utc_from_timestamp(hour_ts),
                    mean=rate,
                    min=rate,
                    max=rate,
                )
            )

        if not statistic_data:
            _LOGGER.warning(
                "Not enough source data to backfill drain rate for %s",
                self.entity_id,
            )
            return

        metadata = StatisticMetaData(
            has_sum=False,
            name=None,
            source="recorder",
            statistic_id=self.entity_id,
            unit_of_measurement=self._attr_native_unit_of_measurement,
            unit_class=None,
            **_MEAN_METADATA,
        )
        async_import_statistics(self.hass, metadata, statistic_data)
        _LOGGER.debug(
            "Backfilled %d drain rate statistics rows for %s",
            len(statistic_data),
            self.entity_id,
        )

    @callback
    def _async_source_changed(self, event: Event[EventStateChangedData]) -> None:
        """Recompute when the source entity changes."""
        self.hass.async_create_task(self._async_update_drain_rate())

    async def _async_recompute(self, now: datetime) -> None:
        """Periodic recomputation callback."""
        await self._async_update_drain_rate()

    async def _async_update_drain_rate(self) -> None:
        """Query history and update the drain rate."""
        end_time = dt_util.utcnow()
        start_time = end_time - timedelta(hours=self._window_hours)

        states = await get_instance(self.hass).async_add_executor_job(
            history.state_changes_during_period,
            self.hass,
            start_time,
            end_time,
            self._source_entity,
        )

        points = self._extract_points(states.get(self._source_entity, []))
        self._attr_native_value = self._compute_rate(points)
        self._attr_available = self._attr_native_value is not None
        self.async_write_ha_state()

    def _compute_rate(self, points: list[tuple[float, float]]) -> float | None:
        """Compute the drain rate from (epoch_seconds, value) points."""
        return _drain_rate_per_hour(points)

    @staticmethod
    def _extract_points(states: list) -> list[tuple[float, float]]:
        """Convert states into (epoch_seconds, value) numeric points."""
        points: list[tuple[float, float]] = []
        for state in states:
            if state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
                continue
            try:
                value = float(state.state)
            except (ValueError, TypeError):
                continue
            points.append((state.last_updated.timestamp(), value))
        return points


class BatteryDrainRateSmoothedSensor(BatteryDrainRateSensor):
    """A drain rate sensor averaging all discharge periods in the window."""

    def __init__(
        self,
        entry: ConfigEntry,
        name: str,
        source_entity: str,
        window_hours: int,
    ) -> None:
        """Initialize the smoothed drain rate sensor."""
        super().__init__(entry, name, source_entity, window_hours)
        self._attr_name = "Drain rate (smoothed)"
        self._attr_unique_id = f"{entry.entry_id}_drain_rate_smoothed"

    def _compute_rate(self, points: list[tuple[float, float]]) -> float | None:
        """Average the drain over the whole window instead of the last streak."""
        return _smoothed_drain_rate_per_hour(points)


class BatteryDrainDurationSensor(BatteryDrainRateSensor):
    """A sensor estimating full battery capacity duration in days."""

    _attr_native_unit_of_measurement = "d"
    _attr_icon = "mdi:calendar-clock"

    def __init__(
        self,
        entry: ConfigEntry,
        name: str,
        source_entity: str,
        window_hours: int,
    ) -> None:
        """Initialize the duration sensor."""
        super().__init__(entry, name, source_entity, window_hours)
        self._attr_name = "Duration"
        self._attr_unique_id = f"{entry.entry_id}_duration"

    def _compute_rate(self, points: list[tuple[float, float]]) -> float | None:
        """Full capacity duration in days from the smoothed drain rate."""
        rate = _smoothed_drain_rate_per_hour(points)
        if rate is None or rate <= 0:
            return None
        return round(100 / 24 / rate, 2)


def _derivatives(points: list[tuple[float, float]]) -> list[float]:
    """Return simple numerical derivatives between consecutive points, in %/h."""
    derivatives: list[float] = []
    for (t_prev, v_prev), (t_cur, v_cur) in zip(points, points[1:]):
        dt_hours = (t_cur - t_prev) / 3600.0
        if dt_hours <= 0:
            continue
        derivatives.append((v_cur - v_prev) / dt_hours)
    return derivatives


def _drain_rate_per_hour(
    points: list[tuple[float, float]],
) -> float | None:
    """Return the drain rate in %/h from the trailing discharge streak.

    Computes the simple numerical derivative between consecutive points,
    then averages the most recent derivatives for as long as they are
    negative (discharging). Returns None if the latest derivative is not
    negative (battery idle or charging). Positive result means discharging.
    """
    if len(points) < 2:
        return None

    derivatives = _derivatives(points)

    # Collect the trailing streak of negative derivatives (discharging).
    streak: list[float] = []
    for derivative in reversed(derivatives):
        if derivative >= 0:
            break
        streak.append(derivative)

    if not streak:
        return None

    mean_derivative = sum(streak) / len(streak)
    # Drain (discharge) is a decrease, so negate to report a positive rate.
    return round(-mean_derivative, 2)


def _smoothed_drain_rate_per_hour(
    points: list[tuple[float, float]],
) -> float | None:
    """Return the average drain rate in %/h over all points in the window.

    Averages every negative derivative (discharge period) in the window,
    not just the trailing streak. Returns None if there was no discharging.
    Positive result means discharging.
    """
    if len(points) < 2:
        return None

    negatives = [d for d in _derivatives(points) if d < 0]
    if not negatives:
        return None

    mean_derivative = sum(negatives) / len(negatives)
    # Drain (discharge) is a decrease, so negate to report a positive rate.
    return round(-mean_derivative, 2)
