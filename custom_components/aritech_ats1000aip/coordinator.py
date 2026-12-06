"""Serialize area control and periodic zone monitoring on the ATS panel."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from time import monotonic

from homeassistant.components import persistent_notification
from homeassistant.config_entries import SOURCE_RECONFIGURE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .area import AreaState
from .const import DOMAIN
from .framing import FrameError
from .protocol import ArmingBlocked, Client, PanelError, PanelFault, valid_pin

LOGGER = logging.getLogger(__name__)
ZONE_POLL_INTERVAL = 1
MONITOR_RETRY_INTERVAL = 3
MAX_MONITOR_RETRY_INTERVAL = 60
CONTROL_SESSION_RELEASE_DELAY = 0.5
DISARM_STATUS_RECHECK_DELAYS = (0.25, 0.75)
MAINTENANCE_DURATION = timedelta(minutes=30)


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
        self.last_zone_activity: dict[int, float] = {}
        self.last_zone_read_at: datetime | None = None
        zones = entry.data.get("zones", ()) if self.monitor_pin else ()
        self.zone_types = {
            zone["index"]: zone["zone_type"] for zone in zones if zone.get("zone_type") is not None
        }
        self._pending_zone_types = {zone["index"] for zone in zones}
        self._monitor_checked_zone_types = False
        self._control_checked_zone_types = False
        self.lock = asyncio.Lock()
        self._closed = False
        self._monitor_retry_at = 0.0
        self._monitor_retry_interval = MONITOR_RETRY_INTERVAL
        self._monitor_error = "De verbinding voor zonemonitoring is verbroken."
        self._monitor_connection: str | None = None
        self._maintenance_timer: asyncio.TimerHandle | None = None

    @property
    def maintenance_paused(self) -> bool:
        return self._maintenance_timer is not None

    @property
    def panel_connection(self) -> str | None:
        """Report direct session health independently of PAC and control handoffs."""
        if self.maintenance_paused:
            return "paused"
        if self.monitor_pin:
            return self._monitor_connection
        return "connected" if self.client is not None else "on_demand"

    async def close(self):
        self._closed = True
        async with self.lock:
            self._cancel_maintenance_timer()
            await self._close()

    async def async_pause_for_maintenance(self) -> None:
        """Give an installer exclusive access without stopping the PAC listener."""
        async with self.lock:
            if self._closed:
                raise HomeAssistantError("De Aritech-integratie is gestopt.")
            if self.maintenance_paused:
                return
            await self._close()
            self._maintenance_timer = self.hass.loop.call_later(
                MAINTENANCE_DURATION.total_seconds(), self._async_maintenance_elapsed
            )
            self.async_set_updated_data(Snapshot({}, {}))

    def _async_maintenance_elapsed(self) -> None:
        self.hass.async_create_task(
            self.async_resume_from_maintenance(timer=self._maintenance_timer)
        )

    async def async_resume_from_maintenance(self, *, timer: asyncio.TimerHandle | None = None) -> None:
        """Resume the normal poll schedule if this pause still applies."""
        async with self.lock:
            if self._closed or not self.maintenance_paused:
                return
            if timer is not None and self._maintenance_timer is not timer:
                return
            self._cancel_maintenance_timer()
            self._monitor_connection = "disconnected" if self.monitor_pin else None
            self.async_set_updated_data(Snapshot({}, {}))

    def _cancel_maintenance_timer(self) -> None:
        if self._maintenance_timer is not None:
            self._maintenance_timer.cancel()
            self._maintenance_timer = None

    async def async_disconnect(self):
        """Release the panel connection when the reconfiguration form opens."""
        async with self.lock:
            await self._close()
            if not self._closed:
                self._monitor_connection = "paused"
                self.async_set_updated_data(Snapshot({}, {}))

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

    async def _refresh_zone_types(self):
        if self.client is None or not self._pending_zone_types:
            return False
        try:
            zone_types = await self.client.zone_types(sorted(self._pending_zone_types))
        except PanelError:
            # A configuration read must not invalidate an already read status.
            await self._close()
            return False

        self._pending_zone_types.difference_update(zone_types)
        if all(self.zone_types.get(index) == code for index, code in zone_types.items()):
            return False

        self.zone_types.update(zone_types)
        zones = [
            {**zone, "zone_type": zone_types[zone["index"]]}
            if zone["index"] in zone_types else zone
            for zone in self.entry.data.get("zones", ())
        ]
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, "zones": zones}
        )
        return True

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
        if zones and all(state is not None for state in zones.values()):
            self.last_zone_read_at = dt_util.utcnow()
        observed_at = monotonic()
        for index, active in zones.items():
            if active is True:
                self.last_zone_activity[index] = observed_at
        self._monitor_retry_interval = MONITOR_RETRY_INTERVAL
        self._monitor_retry_at = 0.0
        if not self._monitor_checked_zone_types:
            self._monitor_checked_zone_types = True
            await self._refresh_zone_types()
        self._monitor_connection = "connected" if self.client is not None else "disconnected"
        return Snapshot(areas, zones)

    async def _async_update_data(self):
        async with self.lock:
            if self._closed or self.maintenance_paused:
                return Snapshot({}, {})
            if self.hass.config_entries.flow.async_progress_by_handler(
                DOMAIN,
                include_uninitialized=True,
                match_context={"source": SOURCE_RECONFIGURE, "entry_id": self.entry.entry_id},
            ):
                await self._close()
                self._monitor_connection = "paused"
                return Snapshot({}, {})
            try:
                if self.monitor_pin:
                    return await self._monitor_snapshot()
                if self.client:
                    return Snapshot(await self._read_areas(), {})
                return self.data if self.last_update_success and self.data else Snapshot({}, {})
            except UpdateFailed:
                self._monitor_connection = "disconnected"
                raise
            except PanelError as err:
                if self.monitor_pin:
                    self._monitor_connection = "disconnected"
                    self._delay_monitor_retry("De verbinding voor zonemonitoring is verbroken.")
                await self._close()
                raise UpdateFailed("De ATS-sessie is verbroken") from err
            except asyncio.CancelledError:
                self._monitor_connection = "disconnected"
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

    async def _prepare_control(self, code):
        if self.client is not None:
            await self._close()
            await asyncio.sleep(CONTROL_SESSION_RELEASE_DELAY)
        attempt = 0
        while True:
            try:
                self.client = await self._connect(code)
                return
            except PanelError as err:
                await self._close()
                if attempt == 0 and not isinstance(err, PanelFault) and isinstance(
                    err.__cause__, (OSError, asyncio.TimeoutError, FrameError)
                ):
                    attempt += 1
                    await asyncio.sleep(CONTROL_SESSION_RELEASE_DELAY)
                    continue
                detail = str(err)
                if isinstance(err, PanelFault) and err.number == 6:
                    detail = "De centrale heeft de pincode geweigerd."
                elif isinstance(err.__cause__, ConnectionResetError):
                    detail = "De centrale heeft de TCP-verbinding afgebroken. Controleer of er nog een andere sessie actief is."
                raise HomeAssistantError(
                    f"Aanmelden bij de centrale mislukt. Er is geen alarmopdracht verstuurd. ({detail})"
                ) from err

    async def _confirm_disarm(self, index, areas):
        for delay in DISARM_STATUS_RECHECK_DELAYS:
            if areas.get(index) is AreaState.DISARMED:
                break
            await asyncio.sleep(delay)
            try:
                areas[index] = await self.client.area_state(index)
            except PanelFault:
                areas[index] = None
                break

    async def _arming_blocked_message(self, error: ArmingBlocked) -> str:
        names = {zone["index"]: zone["name"] for zone in self.entry.data.get("zones", ()) if zone.get("name")}
        missing = {issue.index for issue in error.issues if issue.family == "ZoneNames" and issue.index not in names}
        if missing and self.client is not None:
            try:
                names.update(await self.client.zone_names(sorted(missing)))
            except PanelFault:
                pass
            except PanelError:
                await self._close()

        message = error.reason
        if error.issues:
            affected = []
            for issue in error.issues:
                name = names.get(issue.index) if issue.family == "ZoneNames" else None
                obj = f"{name} ({issue.object_label.lower()})" if name else issue.object_label
                affected.append(f"{obj} · {issue.label}")
            message += " " + ", ".join(affected) + "."
        if not error.complete:
            message += " De centrale gaf geen volledige probleemlijst terug."
        return message

    async def _operate(self, index, operation, code):
        zones = self.data.zones if self.monitor_pin and self.last_update_success and self.data else {}
        try:
            await self._prepare_control(code)
        except HomeAssistantError:
            self.async_set_updated_data(Snapshot({}, zones))
            raise

        # Send once. A missing reply does not establish whether the panel acted.
        command_error = None
        try:
            await self.client.command(index, operation)
        except PanelError as err:
            command_error = err
        if isinstance(command_error, ArmingBlocked) and not command_error.session_usable:
            await self._close()
            self.async_set_updated_data(Snapshot({}, zones))
            raise HomeAssistantError(await self._arming_blocked_message(command_error)) from command_error
        try:
            areas = await self._read_areas()
            if command_error is None and operation == "disarm":
                await self._confirm_disarm(index, areas)
        except PanelError as err:
            await self._close()
            self.async_set_updated_data(Snapshot({}, zones))
            if isinstance(command_error, ArmingBlocked):
                raise HomeAssistantError(await self._arming_blocked_message(command_error)) from command_error
            raise HomeAssistantError(
                "De gebiedsstatus kon na de bediening niet worden gelezen. "
                "Controleer de stand van de centrale voordat je opnieuw probeert."
            ) from err
        # Names are optional metadata. Keep the confirmed status if their read fails.
        try:
            self._update_area_names(await self.client.area_names())
        except PanelFault:
            pass
        except PanelError:
            await self._close()
        finally:
            self.async_set_updated_data(Snapshot(areas, zones))
        if isinstance(command_error, ArmingBlocked):
            raise HomeAssistantError(await self._arming_blocked_message(command_error)) from command_error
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

        if self.client is not None and not self._control_checked_zone_types:
            self._control_checked_zone_types = True
            if await self._refresh_zone_types():
                self.async_set_updated_data(Snapshot(areas, zones))

    async def operate(self, index: int, operation: str, code: str | None):
        notification_id = f"{DOMAIN}_{self.entry.entry_id}_area_{index}"
        async with self.lock:
            if self._closed:
                raise HomeAssistantError("De Aritech-integratie is gestopt.")
            if self.maintenance_paused:
                raise HomeAssistantError("De paneelverbinding is gepauzeerd voor installateursonderhoud.")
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
                name = next(
                    (area["name"] for area in self.entry.data["areas"]
                     if area["index"] == index and area.get("name")),
                    f"Gebied {index}",
                )
                persistent_notification.async_create(
                    self.hass, str(err), f"Aritech · {name}", notification_id
                )
                raise
            except asyncio.CancelledError:
                await self._close()
                raise
            persistent_notification.async_dismiss(self.hass, notification_id)
