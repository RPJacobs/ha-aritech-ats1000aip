"""Direct panel diagnostics and PAC feedback."""

from datetime import timedelta

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .pac_entity import PacEntity

ZONE_READ_DISPLAY_INTERVAL = timedelta(minutes=1)


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    entities = [PanelConnection(coordinator, "panel_connection")]
    if coordinator.monitor_pin:
        entities.append(LastZoneRead(coordinator, "last_zone_read"))
    pac = coordinator.pac
    if pac is not None:
        entities.extend([
            LastTest(pac, "test", "PAC laatste online-test"),
            LastReport(pac, "log", "PAC laatste melding"),
            *(SwitchReport(pac, area) for area in entry.data["areas"]),
        ])
    async_add_entities(entities)


class PanelDiagnostic(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, key):
        super().__init__(coordinator)
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.serial}-{key}"
        self._attr_device_info = {"identifiers": {(DOMAIN, coordinator.serial)}}

    @property
    def available(self):
        # A failed poll is itself useful diagnostic information.
        return True


class PanelConnection(PanelDiagnostic):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["connected", "disconnected", "on_demand", "paused"]

    @property
    def native_value(self):
        return self.coordinator.panel_connection


class LastZoneRead(PanelDiagnostic):
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator, key):
        super().__init__(coordinator, key)
        self._attr_native_value = coordinator.last_zone_read_at
        self._last_connection = coordinator.panel_connection

    @callback
    def _handle_coordinator_update(self) -> None:
        latest = self.coordinator.last_zone_read_at
        connection = self.coordinator.panel_connection
        connection_changed = connection != self._last_connection
        self._last_connection = connection
        previous = self._attr_native_value
        if latest == previous:
            return
        # Avoid recording one timestamp per second during healthy monitoring.
        if connection_changed or previous is None or latest - previous >= ZONE_READ_DISPLAY_INTERVAL:
            self._attr_native_value = latest
            super()._handle_coordinator_update()


class LastTest(PacEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        return self.pac.last_test


class LastReport(PacEntity, SensorEntity):
    # Keep existing state-based automations working when users upgrade.
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    @property
    def report(self):
        return self.pac.last_event

    @property
    def native_value(self):
        if not self.report:
            return None
        names = ", ".join(self.report["names"])
        label = f"{self.report['code']} · {self.report['description']}"
        return (f"{label} ({names})" if names else label)[:255]

    @property
    def extra_state_attributes(self):
        return self.report


class SwitchReport(LastReport):
    def __init__(self, pac, area):
        self.index = area["index"]
        super().__init__(pac, f"switch-{self.index}", f"PAC schakelmelding · {area['name']}")

    @property
    def report(self):
        return self.pac.switches.get(self.index, {})

    @property
    def native_value(self):
        return self.report.get("state")
