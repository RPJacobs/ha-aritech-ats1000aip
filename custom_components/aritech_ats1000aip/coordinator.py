"""Serialize area control and periodic zone monitoring on the ATS panel."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
import logging
from time import monotonic

from homeassistant.components import persistent_notification
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .area import AreaState
from .const import DOMAIN
from .protocol import Client, PanelError, PanelFault, valid_pin

LOGGER = logging.getLogger(__name__)
ZONE_POLL_INTERVAL = 3
MAX_MONITOR_RETRY_INTERVAL = 60


@dataclass(frozen=True)
class Snapshot:
    areas: dict[int, AreaState | None]
    zones: dict[int, bool | None]


class Coordinator(DataUpdateCoordinator[Snapshot]):
    def __init__(self, hass, entry, client):
        self.monitor_pin = entry.data.get("monitor_pin")
        super().__init__(
            hass, LOGGER, name=DOMAIN, config_entry=entry,
            update_interval=timedelta(seconds=ZONE_POLL_INTERVAL if self.monitor_pin else 15),
        )
        self.pac = None
        self.entry = entry
        self.client = client
        self.serial = entry.data["serial"]
        self.lock = asyncio.Lock()
        self._closed = False
        self._monitor_retry_at = 0.0
        self._monitor_retry_interval = ZONE_POLL_INTERVAL
        self._monitor_error = "De verbinding voor zonemonitoring is verbroken."

    async def close(self):
        self._closed = True
        async with self.lock:
            await self._close()

    @asynccontextmanager
    async def async_suspend_for_setup(self):
        """Let reconfiguration validate credentials without a competing session."""
        async with self.lock:
            await self._close()
            yield

    async def _close(self):
        client, self.client = self.client, None
        if client:
            await client.close()

    async def _connect(self, pin, *, monitor_only=False):
        client = await Client.open(self.entry.data["host"], self.entry.data["port"])
        connected = False
        try:
            identity = await client.login(self.entry.data["key"], pin, monitor_only=monitor_only)
            if identity.serial != self.serial:
                raise PanelError("Het ingestelde adres hoort bij een andere centrale.")
            connected = True
            return client
        finally:
            if not connected:
                await client.close()

    async def _read_areas(self):
        areas = {}
        for area in self.entry.data["areas"]:
            index = area["index"]
            try:
                areas[index] = await self.client.area_state(index)
            except PanelFault:
                areas[index] = None
        return areas

    def _delay_monitor_retry(self, message):
        self._monitor_error = message
        self._monitor_retry_at = monotonic() + self._monitor_retry_interval
        self._monitor_retry_interval = min(self._monitor_retry_interval * 2, MAX_MONITOR_RETRY_INTERVAL)

    async def _monitor_snapshot(self):
        if self.client is None:
            if monotonic() < self._monitor_retry_at:
                raise UpdateFailed(self._monitor_error)
            try:
                self.client = await self._connect(self.monitor_pin, monitor_only=True)
            except PanelFault as err:
                if err.number == 6:
                    self._monitor_retry_at = float("inf")
                    self._monitor_error = "De centrale weigert de monitorpincode. Configureer zonemonitoring opnieuw."
                elif err.number == 2:
                    self._delay_monitor_retry("De centrale is bezet of weigert het monitoringprofiel.")
                else:
                    raise
                raise UpdateFailed(self._monitor_error) from err

        areas = await self._read_areas()
        zones = await self.client.read_zone_states([zone["index"] for zone in self.entry.data.get("zones", ())])
        self._monitor_retry_interval = ZONE_POLL_INTERVAL
        self._monitor_retry_at = 0.0
        return Snapshot(areas, zones)

    async def _async_update_data(self):
        async with self.lock:
            if self._closed:
                return Snapshot({}, {})
            try:
                if self.monitor_pin:
                    return await self._monitor_snapshot()
                return Snapshot(await self._read_areas(), {}) if self.client else Snapshot({}, {})
            except PanelError as err:
                if self.monitor_pin:
                    self._delay_monitor_retry("De verbinding voor zonemonitoring is verbroken.")
                await self._close()
                raise UpdateFailed("De ATS-sessie is verbroken") from err
            except asyncio.CancelledError:
                await self._close()
                raise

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
        zones = self.data.zones if self.monitor_pin and self.last_update_success and self.data else {}
        await self._close()
        try:
            self.client = await self._connect(code)
            names = await self.client.area_names()
        except PanelError as err:
            await self._close()
            self.async_set_updated_data(Snapshot({}, zones))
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
            areas = await self._read_areas()
        except PanelError as err:
            await self._close()
            self.async_set_updated_data(Snapshot({}, zones))
            raise HomeAssistantError(
                "De gebiedsstatus kon na de bediening niet worden gelezen. "
                "Controleer de stand van de centrale voordat je opnieuw probeert."
            ) from err
        self.async_set_updated_data(Snapshot(areas, zones))
        if command_error is not None:
            raise HomeAssistantError(
                f"De centrale heeft de opdracht niet bevestigd. Controleer de gebiedsstatus "
                f"voordat je opnieuw probeert. ({command_error})"
            ) from command_error

        state = areas.get(index)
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
            if self._closed:
                raise HomeAssistantError("De Aritech-integratie is gestopt.")
            try:
                if not isinstance(code, str) or not valid_pin(code):
                    raise HomeAssistantError("Voer een viercijferige pincode in en probeer opnieuw.")
                if code == self.monitor_pin:
                    raise HomeAssistantError("Gebruik voor alarmbediening een andere pincode dan die van de monitorgebruiker.")
                try:
                    await self._operate(index, operation, code)
                finally:
                    if self.monitor_pin:
                        await self._close()
            except HomeAssistantError as err:
                persistent_notification.async_create(
                    self.hass, str(err), f"Aritech · gebied {index}", notification_id
                )
                raise
            except asyncio.CancelledError:
                await self._close()
                raise
            persistent_notification.async_dismiss(self.hass, notification_id)
