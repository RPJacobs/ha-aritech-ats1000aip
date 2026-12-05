"""Receive Aritech SIA+ reports over the panel's Osborne-Hoffman TCP path."""

import asyncio
from datetime import datetime
from ipaddress import ip_address
import logging
import re

from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from ._pysia.account import SIAAccount
from ._pysia.aio.server import SIAServerOH
from ._pysia.event import NAKEvent, SIAEvent
from ._pysia.utils import Counter
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
SWITCH = {
    **dict.fromkeys(("CL", "CA", "CB", "CP", "CQ", "CS"), "Ingeschakeld"),
    **dict.fromkeys(("CG", "CF", "NE", "NF"), "Deels ingeschakeld"),
    "NL": "Nachtstand",
    **dict.fromkeys(("OP", "OA", "OB", "OG", "OQ", "OR", "OS", "NP", "NO"), "Uitgeschakeld"),
}
CONDITIONS = {
    "power": {"AT": False, "AR": True},
    "smoke": {"GA": True, "GH": False, "FA": True, "FH": False, "FR": False, "KA": True, "KH": False},
    "moisture": {"WA": True, "WH": False},
}


class AccountReceiver(SIAServerOH):
    """Apply the configured account allowlist to OH heartbeats as well."""

    def parse_and_check_event(self, data):
        event = super().parse_and_check_event(data)
        if isinstance(event, SIAEvent) and event.account not in self.accounts:
            return NAKEvent()
        return event


class Pac:
    def __init__(self, hass, entry, settings):
        self.hass = hass
        self.entry = entry
        self.host = ip_address(entry.data["host"])
        self.port = settings["port"]
        self.account = settings["account"]
        self.timeout = settings["interval"] * 60 + 30
        self.default_area = settings.get("area", 0)
        self.signal = f"{DOMAIN}_pac_{entry.entry_id}"
        self.report_signal = f"{self.signal}_report"
        self.online = None
        self.last_test = None
        self.last_event = {}
        self.switches = {}
        self.area_states = {}
        self.conditions = {}
        self._server = None
        self._connections = set()
        self._expiry = None
        self._retry = None
        self._stopping = False
        account = SIAAccount(
            account_id=self.account, key=settings.get("key") or None,
            allowed_timeband=None if settings.get("ignore_timestamps") else (80, 40),
        )
        self._handler = AccountReceiver({self.account: account}, self.receive, Counter())

    async def start(self):
        if self._stopping:
            return
        try:
            self._server = await asyncio.start_server(
                self._accept, "0.0.0.0" if self.host.version == 4 else "::", self.port,
                reuse_port=False,
            )
        except OSError as err:
            if self.online is not False:
                _LOGGER.error("PAC cannot listen on TCP port %d: %s", self.port, err)
            self._offline()
            self._retry = self.hass.loop.call_later(30, self._retry_start)
            return
        if self._stopping:
            self._server.close()
            await self._server.wait_closed()
            return
        self._arm_timer()

    def _retry_start(self):
        self._retry = None
        if not self._stopping:
            self.hass.async_create_task(self.start())

    async def _accept(self, reader, writer):
        peer = writer.get_extra_info("peername")
        try:
            if not peer or self._stopping or ip_address(peer[0]) != self.host:
                return
            self._connections.add(writer)
            await self._handler.handle_line(reader, writer)
        except (ConnectionError, OSError):
            pass
        finally:
            self._connections.discard(writer)
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    def _arm_timer(self):
        if self._expiry is not None:
            self._expiry.cancel()
        self._expiry = self.hass.loop.call_later(self.timeout, self._offline)

    def _offline(self):
        self._expiry = None
        self.online = False
        self.area_states.clear()
        async_dispatcher_send(self.hass, self.signal)

    async def close(self):
        self._stopping = True
        self._handler.shutdown_flag = True
        for timer in (self._retry, self._expiry):
            if timer:
                timer.cancel()
        if self._server:
            self._server.close()
        for writer in tuple(self._connections):
            writer.close()
        if self._server:
            await self._server.wait_closed()

    async def receive(self, event):
        if self._stopping or str(event.account) != self.account:
            return
        now = dt_util.utcnow()
        code = event.code or ""
        content = str(event.message or "")
        names = [name.strip() for name in re.findall(r"'([^']+)'", content) if name.strip()]
        index = event.ri if event.ri is not None else event.partition
        try:
            area = int(index) if index is not None else self.default_area
        except (ValueError, TypeError):
            area = 0
        stamp = event.timestamp
        report = {
            "code": code, "received_at": now.isoformat(),
            "panel_timestamp": stamp.isoformat() if isinstance(stamp, datetime) else stamp,
            "sequence": event.sequence, "area": area or None,
            "area_source": ("panel" if index is not None else "configured") if area else None,
            "description": getattr(event.sia_code, "description", None) or code,
            "names": names, "message": content or None,
            "reference": event.id,
        }
        if code == "RP":
            self.last_test = now
            self.online = True
            self._arm_timer()
        elif code:
            self.last_event = report
            if label := SWITCH.get(code):
                self.switches[area] = {**report, "state": label}
                # A generic partial closing does not distinguish home from night.
                self.area_states[area] = {
                    "Uitgeschakeld": "disarmed", "Ingeschakeld": "armed_away", "Nachtstand": "armed_night",
                }.get(label)
            elif code in {"BA", "PA", "JA", "TA"}:
                self.area_states[area] = "triggered"
            elif code in {"BR", "PR", "TR"}:
                self.area_states.pop(area, None)
            for kind, codes in CONDITIONS.items():
                if code in codes and (area or kind == "power"):
                    self.conditions[(kind, 0 if kind == "power" else area)] = codes[code]

            async_dispatcher_send(self.hass, self.report_signal, report)

        # Preserve the event contract of the outgoing SIA integration for automations.
        payload = {key: getattr(event, key, None) for key in (
            "receiver", "line", "account", "sequence", "content", "ti", "id", "ri",
            "code", "message", "x_data", "event_qualifier", "event_type", "partition",
        )}
        payload.update(
            message_type=getattr(event.message_type, "value", event.message_type),
            timestamp=report["panel_timestamp"],
            extended_data=[{k: getattr(item, k, None) for k in (
                "identifier", "name", "description", "length", "characters", "value"
            )} for item in event.extended_data] if event.extended_data is not None else None,
            sia_code={k: getattr(event.sia_code, k, None) for k in (
                "code", "type", "description", "concerns"
            )} if event.sia_code else None,
        )
        self.hass.bus.async_fire(f"sia_event_{self.port}_{self.account}", payload)
        async_dispatcher_send(self.hass, self.signal)
