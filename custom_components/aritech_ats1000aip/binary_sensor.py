"""Expose opt-in zone monitoring and PAC conditions."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .pac_entity import PacEntity
from .zone_device_class import zone_device_class


async def async_setup_entry(hass, entry, async_add_entities):
    zones = entry.data.get("zones", ()) if entry.data.get("monitor_pin") else ()
    entities = [ATSZone(entry.runtime_data, zone) for zone in zones]
    _update_zone_registry(hass, entry, {entity.unique_id for entity in entities})
    pac = entry.runtime_data.pac
    if pac is not None:
        cls = BinarySensorDeviceClass
        entities.extend((PacBinary(pac, "online", cls.CONNECTIVITY, "PAC online"),
                         PacBinary(pac, "power", cls.POWER, "PAC netspanning")))
        for area in entry.data["areas"]:
            index, name = area["index"], area["name"]
            entities.extend((PacBinary(pac, "smoke", cls.SMOKE, f"PAC rook · {name}", index),
                             PacBinary(pac, "moisture", cls.MOISTURE, f"PAC water · {name}", index)))
    async_add_entities(entities)


def _update_zone_registry(hass, entry, available_ids):
    """Keep old zones disabled until their monitoring access is configured."""
    registry = er.async_get(hass)
    prefix = f"{entry.data['serial']}-zone-"
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.platform != DOMAIN or entity.domain != "binary_sensor" or not entity.unique_id.startswith(prefix):
            continue
        if entity.unique_id not in available_ids and entity.disabled_by is None:
            registry.async_update_entity(entity.entity_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION)
        elif entity.unique_id in available_ids and entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION:
            if not entry.pref_disable_new_entities:
                registry.async_update_entity(entity.entity_id, disabled_by=None)


class ATSZone(CoordinatorEntity, BinarySensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, zone):
        super().__init__(coordinator)
        self.index = zone["index"]
        self._attr_name = zone["name"]
        self._attr_extra_state_attributes = {"ats_area_numbers": list(zone["areas"])}
        self._set_zone_type(zone.get("zone_type"))
        info = coordinator.entry.data
        self._attr_unique_id = f"{info['serial']}-zone-{self.index}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, info["serial"])},
            "name": info["name"], "manufacturer": "Aritech",
            "model": info["model"], "sw_version": info["firmware"],
        }

    def _set_zone_type(self, zone_type):
        self._zone_type = zone_type
        self._attr_device_class = zone_device_class(zone_type, self._attr_name)
        if zone_type is not None:
            self._attr_extra_state_attributes = {
                **self._attr_extra_state_attributes, "ats_zone_type": zone_type
            }

    @callback
    def _handle_coordinator_update(self) -> None:
        zone_type = self.coordinator.zone_types.get(self.index)
        if zone_type is not None and zone_type != self._zone_type:
            old_device_class = self._attr_device_class
            self._set_zone_type(zone_type)
            if self.registry_entry and self._attr_device_class != old_device_class:
                er.async_get(self.hass).async_update_entity(
                    self.entity_id, original_device_class=self._attr_device_class
                )
        super()._handle_coordinator_update()

    @property
    def available(self):
        return super().available and self.is_on is not None

    @property
    def is_on(self):
        data = self.coordinator.data
        return data.zones.get(self.index) if data else None


class PacBinary(PacEntity, BinarySensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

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
