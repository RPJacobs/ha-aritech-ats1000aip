"""Home Assistant entity lifecycle shared by push-based PAC entities."""

from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN


class PacDeviceEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, pac, key, label=None):
        self.pac = pac
        if label is not None:
            self._attr_name = label
        serial = pac.entry.data["serial"]
        self._attr_unique_id = f"{serial}-pac-{key}"
        self._attr_device_info = {"identifiers": {(DOMAIN, serial)}}


class PacEntity(PacDeviceEntity):
    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self.pac.signal, self.async_write_ha_state)
        )
