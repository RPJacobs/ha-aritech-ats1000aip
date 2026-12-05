"""Expose each permitted area using Home Assistant's alarm panel format."""

from homeassistant.components.alarm_control_panel import (
    CONF_DEFAULT_CODE,
    DOMAIN as ALARM_DOMAIN,
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
    CodeFormat,
)
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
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
        rights = area["rights"]
        # A monitoring setup sees area status; operation rights are checked with the supplied PIN.
        if rights is None or rights & 1:
            features |= AlarmControlPanelEntityFeature.ARM_AWAY
        if rights is None or rights & 2:
            features |= AlarmControlPanelEntityFeature.ARM_HOME | AlarmControlPanelEntityFeature.ARM_NIGHT
        self._attr_supported_features = features

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        if pac := self.coordinator.pac:
            self.async_on_remove(
                async_dispatcher_connect(self.hass, pac.signal, self.async_write_ha_state)
            )

    @callback
    def _async_read_entity_options(self) -> None:
        # HA would otherwise supply this code to service calls and hide the keypad.
        self._alarm_control_panel_option_default_code = None
        if self.registry_entry:
            options = self.registry_entry.options.get(ALARM_DOMAIN, {})
            if CONF_DEFAULT_CODE in options:
                kept = {key: value for key, value in options.items() if key != CONF_DEFAULT_CODE}
                er.async_get(self.hass).async_update_entity_options(
                    self.entity_id, ALARM_DOMAIN, kept or None
                )

    @property
    def extra_state_attributes(self):
        pac = self.coordinator.pac
        if pac and (report := pac.switches.get(self.index)):
            return {"pac_code": report["code"], "pac_report": report["state"],
                    "pac_names": report["names"], "pac_received_at": report["received_at"]}
        return {}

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
        data = self.coordinator.data
        direct = data.areas.get(self.index) if self.coordinator.last_update_success and data else None
        if direct and (self.coordinator.client is not None or self.coordinator.monitor_pin):
            return AlarmControlPanelState(direct.value)
        pac = self.coordinator.pac
        if pac and pac.online and (state := pac.area_states.get(self.index)):
            return AlarmControlPanelState(state)
        return AlarmControlPanelState(direct.value) if direct else None

    async def async_alarm_arm_away(self, code=None):
        await self.coordinator.operate(self.index, "away", code)

    async def async_alarm_arm_home(self, code=None):
        await self.coordinator.operate(self.index, "home", code)

    async def async_alarm_arm_night(self, code=None):
        await self.coordinator.operate(self.index, "night", code)

    async def async_alarm_disarm(self, code=None):
        await self.coordinator.operate(self.index, "disarm", code)
