"""Expose the active state of zones associated with permitted areas."""

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(ATSZone(entry.runtime_data, zone) for zone in entry.data["zones"])


class ATSZone(CoordinatorEntity, BinarySensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, zone):
        super().__init__(coordinator)
        self.index = zone["index"]
        self._attr_name = zone["name"]
        self._attr_extra_state_attributes = {"ats_area_numbers": list(zone["areas"])}
        info = coordinator.entry.data
        self._attr_unique_id = f"{info['serial']}-zone-{self.index}"
        self._attr_device_info = {"identifiers": {(DOMAIN, info["serial"])}}

    @property
    def available(self):
        return super().available and self.is_on is not None

    @property
    def is_on(self):
        data = self.coordinator.data
        return data.zones.get(self.index) if data else None
