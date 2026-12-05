"""Share one volatile ATS connection across the Home Assistant entities."""

import asyncio
from dataclasses import dataclass
from datetime import timedelta
import logging

from homeassistant.components import persistent_notification
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .area import AreaState
from .const import DOMAIN
from .protocol import Client, PanelError, PanelFault, valid_pin

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Snapshot:
    areas: dict[int, AreaState | None]
    zones: dict[int, bool | None]


class Coordinator(DataUpdateCoordinator[Snapshot]):
    def __init__(self, hass, entry, client):
        super().__init__(hass, LOGGER, name=DOMAIN, config_entry=entry, update_interval=timedelta(seconds=15))
        self.pac = None
        self.entry = entry
        self.client = client
        self.serial = entry.data["serial"]
        self.lock = asyncio.Lock()

    async def close(self):
        async with self.lock:
            await self._close()

    async def _close(self):
        client, self.client = self.client, None
        if client:
            await client.close()

    async def _read_snapshot(self):
        if self.client is None:
            return Snapshot({}, {})

        areas = {}
        zones = {}
        try:
            for area in self.entry.data["areas"]:
                index = area["index"]
                try:
                    areas[index] = await self.client.area_state(index)
                except PanelFault:
                    areas[index] = None
            for zone in self.entry.data["zones"]:
                index = zone["index"]
                try:
                    zones[index] = await self.client.zone_active(index)
                except PanelFault:
                    zones[index] = None
        except PanelError:
            await self._close()
            raise
        return Snapshot(areas, zones)

    async def _async_update_data(self):
        async with self.lock:
            try:
                return await self._read_snapshot()
            except PanelError as err:
                raise UpdateFailed("De ATS-sessie is verbroken") from err

    def _update_area_names(self, names):
        areas = self.entry.data["areas"]
        updated = [
            {**area, "name": names.get(area["index"]) or area["name"]}
            for area in areas
        ]
        if updated != areas:
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, "areas": updated}
            )

    async def _operate(self, index, operation, code):
        if not isinstance(code, str) or not valid_pin(code):
            raise HomeAssistantError("Voer een viercijferige pincode in en probeer opnieuw.")

        await self._close()
        try:
            self.client = await Client.open(self.entry.data["host"], self.entry.data["port"])
            identity = await self.client.login(self.entry.data["key"], code)
            if identity.serial != self.serial:
                raise PanelError("Het ingestelde adres hoort bij een andere centrale.")
            names = await self.client.area_names()
        except PanelError as err:
            await self._close()
            self.async_set_updated_data(Snapshot({}, {}))
            raise HomeAssistantError(
                f"Aanmelden of uitlezen mislukt. Er is geen alarmopdracht verstuurd. "
                f"Probeer opnieuw met je pincode. ({err})"
            ) from err
        self._update_area_names(names)

        # Send once. A missing reply does not establish whether the panel acted.
        command_error = None
        try:
            await self.client.command(index, operation)
        except PanelError as err:
            command_error = err
        try:
            snapshot = await self._read_snapshot()
        except PanelError as err:
            self.async_set_updated_data(Snapshot({}, {}))
            raise HomeAssistantError(
                "De gebiedsstatus kon na de bediening niet worden gelezen. "
                "Controleer de stand van de centrale voordat je opnieuw probeert."
            ) from err
        self.async_set_updated_data(snapshot)
        if command_error is not None:
            raise HomeAssistantError(
                f"De centrale heeft de opdracht niet bevestigd. Controleer de gebiedsstatus "
                f"voordat je opnieuw probeert. ({command_error})"
            ) from command_error

        state = snapshot.areas.get(index)
        expected = {
            "away": AreaState.ARMED_AWAY, "home": AreaState.ARMED_HOME,
            "night": AreaState.ARMED_NIGHT, "disarm": AreaState.DISARMED,
        }[operation]
        if state is not expected and not (operation != "disarm" and state is AreaState.ARMING):
            raise HomeAssistantError(
                "De uitgelezen gebiedsstatus bevestigt de opdracht niet. "
                "Controleer de stand van de centrale voordat je opnieuw probeert."
            )

    async def operate(self, index: int, operation: str, code: str | None):
        notification_id = f"{DOMAIN}_{self.entry.entry_id}_area_{index}"
        async with self.lock:
            try:
                await self._operate(index, operation, code)
            except HomeAssistantError as err:
                persistent_notification.async_create(
                    self.hass, str(err), f"Aritech · gebied {index}", notification_id
                )
                raise
            persistent_notification.async_dismiss(self.hass, notification_id)
