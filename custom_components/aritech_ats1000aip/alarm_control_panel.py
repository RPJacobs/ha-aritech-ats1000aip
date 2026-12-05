"""Expose each permitted area using Home Assistant's alarm panel format."""

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity, AlarmControlPanelEntityFeature, AlarmControlPanelState, CodeFormat,
)
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(ATSAlarm(entry.runtime_data, area) for area in entry.data["areas"])


class ATSAlarm(CoordinatorEntity, AlarmControlPanelEntity):
    _attr_has_entity_name = True
    _attr_code_format = CodeFormat.NUMBER
    _attr_code_arm_required = True

    def __init__(self, coordinator, area):
        super().__init__(coordinator)
        self.index = area["index"]
        self._attr_name = area["name"]
        info = coordinator.entry.data
        self._attr_unique_id = f"{info['serial']}-area-{self.index}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, info["serial"])},
            "name": info["name"], "manufacturer": "Aritech",
            "model": info["model"], "sw_version": info["firmware"],
        }
        features = AlarmControlPanelEntityFeature(0)
        if area["rights"] & 1:
            features |= AlarmControlPanelEntityFeature.ARM_AWAY
        if area["rights"] & 2:
            features |= AlarmControlPanelEntityFeature.ARM_HOME | AlarmControlPanelEntityFeature.ARM_NIGHT
        self._attr_supported_features = features

    @property
    def available(self):
        # A new user action opens its own authenticated session, even after a failure.
        return True

    @callback
    def _handle_coordinator_update(self) -> None:
        for area in self.coordinator.entry.data["areas"]:
            if area["index"] == self.index:
                if area["name"] != self._attr_name:
                    self._attr_name = area["name"]
                    if self.registry_entry:
                        er.async_get(self.hass).async_update_entity(
                            self.entity_id, original_name=area["name"]
                        )
                break
        super()._handle_coordinator_update()

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        if not self.coordinator.last_update_success or self.coordinator.client is None:
            return None
        data = self.coordinator.data
        state = data.areas.get(self.index) if data else None
        return AlarmControlPanelState(state.value) if state else None

    async def async_alarm_arm_away(self, code=None):
        await self.coordinator.operate(self.index, "away", code)

    async def async_alarm_arm_home(self, code=None):
        await self.coordinator.operate(self.index, "home", code)

    async def async_alarm_arm_night(self, code=None):
        await self.coordinator.operate(self.index, "night", code)

    async def async_alarm_disarm(self, code=None):
        await self.coordinator.operate(self.index, "disarm", code)
