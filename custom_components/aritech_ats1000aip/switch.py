"""Let another authorized client use the direct panel connection."""

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([InstallerAccess(entry.runtime_data)])


class InstallerAccess(CoordinatorEntity, SwitchEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "installer_access"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:tools"

    def __init__(self, coordinator):
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.serial}-installer-access"
        self._attr_device_info = {"identifiers": {(DOMAIN, coordinator.serial)}}

    @property
    def available(self) -> bool:
        # Access must be controllable even if a monitor request failed.
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.maintenance_paused

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_pause_for_maintenance()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_resume_from_maintenance()
