"""Surface SIA+ reports and area switching on the panel's device page."""

from homeassistant.components.event import EventEntity
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .pac import CONDITIONS, SWITCH
from .pac_entity import PacDeviceEntity

SWITCH_TYPES = {
    "Ingeschakeld": "armed",
    "Deels ingeschakeld": "part_armed",
    "Nachtstand": "night_armed",
    "Uitgeschakeld": "disarmed",
}


async def async_setup_entry(hass, entry, async_add_entities):
    pac = entry.runtime_data.pac
    if pac is not None:
        async_add_entities([
            PacReportEvent(pac),
            *(AreaSwitchEvent(pac, area) for area in entry.data["areas"]),
        ])


class SiaEvent(PacDeviceEntity, EventEntity):
    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self.pac.report_signal, self._receive_report)
        )


class PacReportEvent(SiaEvent):
    _attr_translation_key = "sia_report"
    _attr_event_types = ["report", "switching", "power", "smoke", "moisture"]

    def __init__(self, pac):
        super().__init__(pac, "report-event")

    @callback
    def _receive_report(self, report):
        code = report["code"]
        if code in SWITCH:
            kind = "switching"
        else:
            kind = next((name for name, codes in CONDITIONS.items() if code in codes), "report")
        self._trigger_event(kind, report)
        self.async_write_ha_state()


class AreaSwitchEvent(SiaEvent):
    _attr_translation_key = "sia_switch"
    _attr_event_types = list(SWITCH_TYPES.values())

    def __init__(self, pac, area):
        self.area = area["index"]
        self._attr_translation_placeholders = {"area": area["name"]}
        super().__init__(pac, f"switch-event-{self.area}")

    @callback
    def _receive_report(self, report):
        label = SWITCH.get(report["code"])
        if report["area"] == self.area and label:
            self._trigger_event(SWITCH_TYPES[label], {**report, "state": label})
            self.async_write_ha_state()
