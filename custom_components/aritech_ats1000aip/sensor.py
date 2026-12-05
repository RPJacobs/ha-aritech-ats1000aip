"""PAC test, latest report and per-area switching feedback."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory

from .pac_entity import PacEntity


async def async_setup_entry(hass, entry, async_add_entities):
    pac = entry.runtime_data.pac
    if pac is not None:
        async_add_entities([
            LastTest(pac, "test", "PAC laatste online-test"),
            LastReport(pac, "log", "PAC laatste melding"),
            *(SwitchReport(pac, area) for area in entry.data["areas"]),
        ])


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
