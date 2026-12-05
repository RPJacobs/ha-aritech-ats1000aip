"""Share one volatile ATS connection across the Home Assistant entities."""

import asyncio
from dataclasses import dataclass
from datetime import timedelta
import logging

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

    async def _async_update_data(self):
        async with self.lock:
            if not self.client:
                raise UpdateFailed("Open de herconfiguratie en voer de paneel-PIN in")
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
            except PanelError as err:
                await self._close()
                raise UpdateFailed("De ATS-sessie is verbroken") from err
            return Snapshot(areas, zones)

    async def operate(self, index: int, operation: str, code: str | None):
        if not isinstance(code, str) or not valid_pin(code):
            raise HomeAssistantError("Voer de viercijferige pincode van het ATS-paneel in.")
        async with self.lock:
            # Always check the action's PIN on the panel, even with an existing monitoring session.
            await self._close()
            client = None
            try:
                client = await Client.open(self.entry.data["host"], self.entry.data["port"])
                identity = await client.login(self.entry.data["key"], code)
                if identity.serial != self.serial:
                    raise PanelError("Het ingestelde IP-adres verwijst naar een andere centrale.")
            except PanelError as err:
                if client:
                    await client.close()
                self.async_set_update_error(UpdateFailed("De ATS-sessie is niet beschikbaar"))
                raise HomeAssistantError(f"Aanmelden bij de centrale mislukt. {err}") from err
            self.client = client
            action_error = None
            try:
                await self.client.command(index, operation)
            except PanelError as err:
                action_error = err

        await self.async_refresh()
        state = self.data.areas.get(index) if self.last_update_success and self.data else None
        expected = {
            "away": AreaState.ARMED_AWAY, "home": AreaState.ARMED_HOME,
            "night": AreaState.ARMED_NIGHT, "disarm": AreaState.DISARMED,
        }[operation]
        if state is expected or (operation != "disarm" and state is AreaState.ARMING):
            return
        if action_error:
            raise HomeAssistantError(f"De centrale heeft de bediening niet bevestigd. {action_error}") from action_error
        raise HomeAssistantError("De actuele gebiedsstatus bevestigt de opdracht niet.")
