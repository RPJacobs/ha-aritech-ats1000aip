"""Expose the active state of zones associated with permitted areas."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .pac_entity import PacEntity


async def async_setup_entry(hass, entry, async_add_entities):
    entities = [ATSZone(entry.runtime_data, zone) for zone in entry.data["zones"]]
    pac = entry.runtime_data.pac
    if pac is not None:
        cls = BinarySensorDeviceClass
        entities.extend((PacBinary(pac, "online", cls.CONNECTIVITY, "PAC online"),
                         PacBinary(pac, "power", cls.POWER, "PAC netspanning")))
        for area in entry.data["areas"]:
            index = area["index"]
            entities.extend((PacBinary(pac, "smoke", cls.SMOKE, f"PAC rook gebied {index}", index),
                             PacBinary(pac, "moisture", cls.MOISTURE, f"PAC water gebied {index}", index)))
    async_add_entities(entities)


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


class PacBinary(PacEntity, BinarySensorEntity):
    def __init__(self, pac, kind, device_class, label, area=0):
        super().__init__(pac, f"{kind}-{area}", label)
        self.kind = kind
        self.area = area
        self._attr_device_class = device_class

    @property
    def is_on(self):
        if self.kind == "online":
            return self.pac.online
        return self.pac.conditions.get((self.kind, self.area))

    @property
    def available(self):
        return self.kind == "online" or self.pac.online is not False
