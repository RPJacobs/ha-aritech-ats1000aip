"""Small ATS1000A-IP client for discovery, status and normal alarm operation."""

import asyncio
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
import re
import secrets
from time import monotonic

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .area import AreaState, AreaStatus
from .framing import FrameError, FrameReader, checked_payload, crc16, frame

PORT = 32000
TIMEOUT = 6
DESCRIPTION = bytes.fromhex("c003500000")
VOID = bytes.fromhex("a00000")
BOOL = bytes.fromhex("a00001")
FAULT = bytes.fromhex("f00000")
AREA_STATUS = bytes.fromhex("a03102")
ZONE_RECORD = bytes.fromhex("a00801")
ZONE_STATUS = bytes.fromhex("a03101")
ZONE_CHANGES = bytes.fromhex("a03001")
CONTROL_STATUS = bytes.fromhex("a02000")
SYSTEM_EVENT = bytes.fromhex("a02001")
CONTROL_LOGIN = bytes.fromhex("c006060b060100010101010a")
# The ATS1000A-IP releases zone names and status with MONITOR and DIAG.
MONITOR_LOGIN = bytes.fromhex("c006060b060000000101000a")
UNAVAILABLE_FAULTS = {1, 2, 3, 65535}
FULL_ZONE_REFRESH_POLLS = 20
MONITOR_AREA_LIMIT = 4  # Model limit from the TITAN ATS1000AIP definition.
ZONE_NAME_RANGES = ((1, 128), (257, 368))
CONTROL = {
    "away": (0x05, 0x01, 1280),
    "home": (0x04, 0x02, 1024),
    "night": (0x10, 0x02, 4096),
    "disarm": (0x03, 0x04, None),
}
ARM_BLOCKS = {
    1: (bytes.fromhex("c0cf522100"), "De centrale meldt een storing die inschakelen blokkeert."),
    2: (bytes.fromhex("c0cf552100"), "De centrale meldt actieve zones die inschakelen blokkeren."),
    3: (bytes.fromhex("c0cf572100"), "De centrale meldt overbrugde zones die bevestiging vereisen."),
}
ISSUE_OBJECTS = {
    1: ("Zone", "ZoneNames"),
    2: ("Gebied", "AreaNames"),
    3: ("Bediendeel", "RASNames"),
    4: ("Uitbreidingsmodule", "DGPNames"),
    5: ("Centrale", None),
    10: ("Systeem", None),
    17: ("Transmissiepad", "DLNames"),
    28: ("Afstandsbediening", "FobNames"),
}
ISSUE_LABELS = {
    1: "Alarm", 2: "Sabotage", 3: "Brandalarm", 4: "Paniekalarm", 5: "Medisch alarm",
    6: "Branddeuralarm", 7: "Melder afgedekt", 8: "Sabotage", 9: "Sirenesabotage",
    10: "Offline", 11: "Storing draadloos signaal", 12: "Lange verbindingsstoring",
    13: "Soaktestalarm", 14: "Alarm", 15: "Uitloopfout", 17: "Netspanningsuitval",
    18: "Accustoring", 19: "Accustoring", 20: "Lage accuspanning",
    21: "Verbindingsstoring", 22: "Verbindingsstoring", 23: "Verbindingsstoring",
    24: "Technische storing", 25: "Zekeringstoring", 26: "Sirenestoring", 27: "Ontvangerstoring",
    29: "Doormeldstoring", 30: "Installateursreset vereist", 31: "Open of actief",
    33: "Melder afgedekt", 34: "Sabotage", 35: "Overbrugd", 36: "Overbrugd",
    38: "Korte verbindingsstoring", 39: "Lange verbindingsstoring", 40: "Geïsoleerd",
    41: "Verbindingsstoring", 42: "Verbindingsstoring", 43: "Vervuild",
}
MAX_ARM_ISSUES = 24
ARM_ISSUE_BUDGET = 3.0
DIAGNOSTIC_TIMEOUT = 1.0


class PanelError(Exception):
    """The panel or transport could not complete a request."""


class PanelFault(PanelError):
    """An authenticated ATS fault response."""

    def __init__(self, number: int):
        super().__init__(f"ATS fault {number}")
        self.number = number


class _InvalidRecord(PanelError):
    """A received record is incomplete or belongs to a different object."""


@dataclass(frozen=True)
class ArmIssue:
    index: int
    family: str | None
    object_label: str
    label: str


class ArmingBlocked(PanelError):
    """The panel identified a condition preventing arming."""

    def __init__(
        self, reason: str, issues: tuple[ArmIssue, ...] = (), complete: bool = False,
        *, session_usable: bool = True,
    ):
        super().__init__(reason)
        self.reason = reason
        self.issues = issues
        self.complete = complete
        self.session_usable = session_usable


@dataclass(frozen=True)
class Identity:
    name: str
    model: str
    firmware: str
    serial: str


@dataclass(frozen=True)
class Area:
    index: int
    name: str
    rights: int | None


@dataclass(frozen=True)
class Zone:
    index: int
    name: str
    areas: tuple[int, ...]
    zone_type: int | None = None


def text(payload: bytes) -> str:
    return payload.split(b"\0", 1)[0].decode("utf-8", errors="replace").strip()


def valid_pin(pin: str) -> bool:
    return bool(re.fullmatch(r"[0-9]{4}", pin))


def panel_key(key: str) -> bytes:
    if not re.fullmatch(r"[0-9]{24}", key):
        raise ValueError("Expected 24 numeric key digits")
    digits = key.encode("ascii")
    packed = bytearray()
    for high, middle, low in zip(digits[::3], digits[1::3], digits[2::3]):
        for value in (high << 4 | middle >> 4, (middle & 15) << 8 | low):
            gray = value ^ (value >> 1)
            packed.append((gray & 3) | ((gray & 1536) >> 3) | ((gray & 192) >> 2) | ((gray & 24) >> 1))
    return bytes(packed)



def crypt(key: bytes, nonce: bytes, serial: bytes, payload: bytes) -> bytes:
    counter = nonce + serial + b"\0\0"
    cipher = Cipher(algorithms.AES(key), modes.CTR(counter)).encryptor()
    return cipher.update(payload) + cipher.finalize()


class Client:
    """One connected session. The user PIN is used only while authenticating."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self._reader = reader
        self._writer = writer
        self._frames = FrameReader()
        self._queue: deque[bytes] = deque()
        self._key: bytes | None = None
        self._serial = b""
        self._authenticated = False
        self._monitor_only = True
        self._titan_arming_issues = False
        self._zone_states: dict[int, bool | None] = {}
        self._zone_polls = 0
        self._zone_changes_supported = True

    @classmethod
    async def open(cls, host: str, port: int = PORT):
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), TIMEOUT)
        except (OSError, asyncio.TimeoutError) as err:
            raise PanelError("Cannot connect to the ATS panel") from err
        return cls(reader, writer)

    async def close(self):
        try:
            if self._authenticated:
                await self.exchange(bytes.fromhex("c00f060000"), VOID)
        except PanelError:
            pass
        finally:
            self._authenticated = False
            self._key = None
            self._writer.close()
            try:
                await asyncio.wait_for(self._writer.wait_closed(), TIMEOUT)
            except (OSError, asyncio.TimeoutError):
                pass

    async def _send(self, payload: bytes):
        packet = payload + crc16(payload).to_bytes(2, "big")
        if self._key is not None:
            nonce = secrets.token_bytes(8)
            packet = nonce + crypt(self._key, nonce, self._serial, packet)
        self._writer.write(frame(packet))
        await self._writer.drain()

    async def _receive(self) -> bytes:
        while not self._queue:
            chunk = await self._reader.read(4096)
            if not chunk:
                raise PanelError("The ATS panel closed the connection")
            self._queue.extend(self._frames.feed(chunk))
        packet = self._queue.popleft()
        if self._key is not None:
            if len(packet) < 11:
                raise PanelError("Truncated encrypted ATS response")
            packet = crypt(self._key, packet[:8], self._serial, packet[8:])
        payload = checked_payload(packet)
        return bytes([payload[0] & 0xF0]) + payload[1:]

    async def exchange(
        self, request: bytes, *expected: bytes, timeout: float = TIMEOUT,
        ignore: tuple[bytes, ...] = (),
    ) -> bytes:
        async def run():
            await self._send(request)
            while True:
                answer = await self._receive()
                if answer.startswith(expected):
                    return answer
                if answer.startswith(bytes.fromhex("c0ca0030")):
                    await self._send(BOOL + b"\x01")
                    continue
                if answer.startswith(ignore):
                    continue
                if answer.startswith(FAULT) and len(answer) >= 5:
                    raise PanelFault(int.from_bytes(answer[3:5], "big"))
                raise PanelError("Unexpected ATS response")
        try:
            return await asyncio.wait_for(run(), timeout)
        except (OSError, asyncio.TimeoutError, FrameError) as err:
            raise PanelError("Invalid or missing ATS response") from err

    async def identify(self) -> Identity:
        answer = await self.exchange(DESCRIPTION, bytes.fromhex("a00850"))
        if len(answer) < 67:
            raise PanelError("Truncated ATS identity")
        identity = Identity(text(answer[4:20]), text(answer[21:37]), text(answer[38:54]), text(answer[55:67]))
        if identity.model.replace("-", "") != "ATS1000AIP" or not re.fullmatch(r"[0-9a-fA-F]{12}", identity.serial):
            raise PanelError("This device is not an ATS1000A-IP")
        self._serial = bytes.fromhex(identity.serial)
        return identity

    async def login(self, key: str, pin: str, *, monitor_only: bool = False) -> Identity:
        if not valid_pin(pin):
            raise ValueError("Expected a four-digit panel PIN")
        identity = await self.identify()
        # The panel expects the description exchange twice before negotiating a session.
        await self.identify()
        self._key = panel_key(key)
        local_part = secrets.token_bytes(8)
        response = await self.exchange(bytes.fromhex("c0f0010009") + local_part + bytes(8), bytes.fromhex("a00009"))
        if len(response) < 11:
            raise PanelError("Truncated ATS session key response")
        await self.exchange(bytes.fromhex("c0f0010000"), VOID)
        self._key = local_part + response[3:11]
        login = MONITOR_LOGIN if monitor_only else CONTROL_LOGIN
        await self.exchange(login + pin.encode("ascii") + bytes(6), VOID)
        self._monitor_only = monitor_only
        self._titan_arming_issues = identity.firmware.startswith("MR_026.")
        self._authenticated = True
        return identity

    async def _name_block(self, kind: int, index: int, *, timeout: float = TIMEOUT) -> tuple[int, list[str]]:
        request = bytes([0xC0, 0x18, kind, 0, 3]) + index.to_bytes(2, "big")
        answer = await self.exchange(request, bytes([0xA0, 0x19, kind]), timeout=timeout)
        if len(answer) < 6 or answer[5] != 16 or (len(answer) - 6) % 16:
            raise _InvalidRecord("Invalid ATS name block")
        first = int.from_bytes(answer[3:5], "big")
        count = (len(answer) - 6) // 16
        if not first <= index < first + count:
            raise _InvalidRecord("ATS name block does not match the request")
        return first, [text(answer[offset:offset + 16]) for offset in range(6, len(answer), 16)]

    async def _names(self, kind: int) -> dict[int, str]:
        names = {}
        valid = None
        try:
            mask = await self.exchange(bytes([0xC0, 0x1A, kind, 0, 0]), bytes([0xA0, 0x1B, kind]))
            valid = {byte * 8 + bit + 1 for byte, flags in enumerate(mask[3:]) for bit in range(8) if flags & (1 << bit)}
        except PanelFault as err:
            if err.number not in UNAVAILABLE_FAULTS:
                raise
            # This firmware may deny getValid.Zones while still allowing zone names.
        ranges = ((1, 8),) if kind == 2 else ZONE_NAME_RANGES
        for low, high in ranges:
            start = low
            while start <= high:
                if valid is not None:
                    next_index = min((index for index in valid if start <= index <= high), default=None)
                    if next_index is None:
                        break
                    start = next_index
                try:
                    first, block = await self._name_block(kind, start)
                except PanelFault as err:
                    if err.number in UNAVAILABLE_FAULTS:
                        break
                    raise
                end = first + len(block)
                for index in range(start, min(end, high + 1)):
                    name = block[index - first]
                    if (valid is None and name) or (valid is not None and index in valid):
                        names[index] = name
                start = end
        return names

    async def area_names(self) -> dict[int, str]:
        """Read the current area labels using the authenticated session."""
        return await self._names(2)

    async def zone_names(self, indices: Iterable[int]) -> dict[int, str]:
        """Read only name blocks that contain the requested zone numbers."""
        requested = {
            index for index in indices if any(low <= index <= high for low, high in ZONE_NAME_RANGES)
        }
        names = {}
        for _ in range(3):
            if not requested:
                break
            index = min(requested)
            try:
                first, block = await self._name_block(1, index, timeout=DIAGNOSTIC_TIMEOUT)
            except PanelFault as err:
                if err.number not in UNAVAILABLE_FAULTS:
                    raise
                requested.remove(index)
                continue
            covered = requested.intersection(range(first, first + len(block)))
            for zone in sorted(covered):
                if name := block[zone - first]:
                    names[zone] = name
            requested.difference_update(covered)
        return names

    async def rights(self, index: int) -> int:
        response = await self.exchange(bytes.fromhex("c0c800000300") + bytes([index]), bytes.fromhex("a02002"))
        self._check_index(response, index, 6)
        return response[5] & 7

    async def _zone_record(self, index: int) -> tuple[int | None, int]:
        response = await self.exchange(bytes.fromhex("c003010003") + index.to_bytes(2, "big"), ZONE_RECORD)
        self._check_index(response, index, 24)
        # The type and area mask follow the 16-byte name in each record variant.
        return response[22] or None, response[23]

    async def zone_types(self, indices: Iterable[int]) -> dict[int, int]:
        """Read the configured types that the current session can access."""
        types = {}
        for index in indices:
            try:
                zone_type, _ = await self._zone_record(index)
            except PanelFault as err:
                if err.number not in UNAVAILABLE_FAULTS:
                    raise
            except _InvalidRecord:
                continue
            else:
                if zone_type is not None:
                    types[index] = zone_type
        return types

    async def inventory(self) -> tuple[list[Area], list[Zone]]:
        areas = []
        for index, name in (await self.area_names()).items():
            try:
                rights = await self.rights(index)
            except PanelFault:
                continue
            if rights:
                areas.append(Area(index, name or f"Area {index}", rights))

        zones = []
        indexes = {area.index for area in areas}
        for index, name in (await self._names(1)).items():
            try:
                zone_type, area_mask = await self._zone_record(index)
            except PanelFault:
                continue
            memberships = tuple(area for area in sorted(indexes) if area_mask & (1 << (area - 1)))
            if memberships:
                zones.append(Zone(index, name or f"Zone {index}", memberships, zone_type))
        linked_areas = {area for zone in zones for area in zone.areas}
        if linked_areas:
            # Valid slots with rights are not necessarily configured partitions.
            configured = []
            for area in areas:
                if area.index in linked_areas:
                    configured.append(area)
                    continue
                try:
                    state = await self.area_state(area.index)
                except PanelFault:
                    continue
                if state is not None and state is not AreaState.DISARMED:
                    configured.append(area)
            areas = configured
        return areas, zones

    async def monitor_areas(self, known_zones: Iterable[Zone] = ()) -> list[Area]:
        """Find readable partitions without using the PIN to request control rights."""
        names = await self.area_names()
        linked_areas = {area for zone in known_zones for area in zone.areas}
        areas = []
        for index in range(1, MONITOR_AREA_LIMIT + 1):
            try:
                state = await self.area_state(index)
            except PanelFault as err:
                if err.number not in UNAVAILABLE_FAULTS:
                    raise
                continue
            if state is None:
                continue

            name = names.get(index) or ""
            default_name = not name or name.casefold() in {f"area {index}", f"gebied {index}"}
            # The panel can also report its unused secondary partitions as disarmed.
            if index > 1 and state is AreaState.DISARMED and default_name and index not in linked_areas:
                continue
            areas.append(Area(index, name or f"Area {index}", None))
        return areas

    async def monitor_zones(self, known_zones: Iterable[Zone] = ()) -> list[Zone]:
        """List zones for which the monitor session can actually read a status."""
        zones = {zone.index: zone for zone in known_zones}
        names = await self._names(1)
        for index, name in names.items():
            previous = zones.get(index)
            if previous is None:
                zones[index] = Zone(index, name or f"Zone {index}", ())
            elif name:
                zones[index] = Zone(index, name, previous.areas, previous.zone_type)
        indices = sorted(zones)
        states = await self.read_zone_states(indices)
        return [zones[index] for index in indices if states[index] is not None]

    @staticmethod
    def _check_index(response: bytes, index: int, minimum: int):
        if len(response) < minimum or int.from_bytes(response[3:5], "big") != index:
            raise _InvalidRecord("ATS response does not match the requested object")

    async def area_state(self, index: int) -> AreaState | None:
        response = await self.exchange(bytes.fromhex("c0cb020003") + index.to_bytes(2, "big"), AREA_STATUS)
        self._check_index(response, index, 15)
        return AreaStatus(
            alarm=bool(response[5] & 8), exit_delay=bool(response[12] & 4),
            full_set=bool(response[5] & 1), part_set_1=bool(response[5] & 2),
            part_set_2=bool(response[14] & 8), unset=bool(response[5] & 4),
        ).state

    async def zone_active(self, index: int) -> bool:
        response = await self.exchange(bytes.fromhex("c0cb010003") + index.to_bytes(2, "big"), ZONE_STATUS)
        self._check_index(response, index, 7)
        return bool(response[5] & 1)

    async def read_zone_states(self, indices: Iterable[int]) -> dict[int, bool | None]:
        """Poll TITAN's zone change bitmap and refresh changed or unknown zones."""
        indices = tuple(indices)
        if not indices:
            return {}
        refresh_all = not self._zone_changes_supported or self._zone_polls % FULL_ZONE_REFRESH_POLLS == 0
        changes = b""
        if not refresh_all:
            try:
                reply = await self.exchange(bytes.fromhex("c0ca010000"), ZONE_CHANGES, VOID)
                if reply.startswith(ZONE_CHANGES):
                    changes = reply[len(ZONE_CHANGES):]
                else:
                    self._zone_changes_supported = False
            except PanelFault as err:
                if err.number not in UNAVAILABLE_FAULTS:
                    raise
                self._zone_changes_supported = False

        self._zone_polls += 1
        for index in indices:
            byte, bit = divmod(index - 1, 8)
            # A missing byte does not prove that a zone stayed unchanged.
            if refresh_all or index not in self._zone_states or byte >= len(changes) or changes[byte] & (1 << bit):
                try:
                    self._zone_states[index] = await self.zone_active(index)
                except PanelFault as err:
                    if err.number not in UNAVAILABLE_FAULTS:
                        raise
                    self._zone_states[index] = None
        return {index: self._zone_states[index] for index in indices}

    async def _read_arm_issues(self, request: bytes, session: bytes, blocked: ArmingBlocked) -> None:
        deadline = monotonic() + ARM_ISSUE_BUDGET
        issues = []
        seen = set()
        try:
            # One additional request can confirm the end of the list.
            for offset in range(MAX_ARM_ISSUES + 1):
                remaining = deadline - monotonic()
                if remaining <= 0:
                    break
                answer = await self.exchange(
                    request + session + bytes([int(offset > 0)]), SYSTEM_EVENT, VOID,
                    timeout=min(DIAGNOSTIC_TIMEOUT, remaining),
                )
                if answer == VOID:
                    blocked.complete = True
                    break
                if offset == MAX_ARM_ISSUES or len(answer) != 15 or not answer.startswith(SYSTEM_EVENT):
                    break
                event_id = int.from_bytes(answer[3:5], "big")
                if event_id in seen:
                    continue
                seen.add(event_id)
                class_id, event_type = answer[10], answer[14]
                if not class_id or not event_type:
                    break
                index = int.from_bytes(answer[11:13], "big")
                object_label, family = ISSUE_OBJECTS.get(class_id, ("Apparaat", None))
                if index:
                    object_label = f"{object_label} {index}"
                issues.append(ArmIssue(index, family, object_label, ISSUE_LABELS.get(event_type, "Storing")))
        except PanelFault:
            pass
        except PanelError:
            # A late reply could be mistaken for an acknowledgement of the cleanup.
            blocked.session_usable = False
        blocked.issues = tuple(issues)

    async def command(self, index: int, operation: str):
        if not 1 <= index <= 8 or operation not in CONTROL:
            raise ValueError("Invalid ATS area or operation")
        if not self._authenticated or self._monitor_only:
            raise PanelError("An authenticated control session is required for alarm actions")
        opcode, required, state_base = CONTROL[operation]
        if not await self.rights(index) & required:
            raise PanelError("The panel user has no permission for this action")
        context = await self.exchange(bytes([0xC0, 0xCC, opcode, 0, 4, 1 << (index - 1), 0]), bytes.fromhex("a00003"))
        if len(context) != 5 or context[3:] == b"\xff\xff":
            raise PanelError("The panel did not open a control context")
        session = context[3:]
        blocked = None
        try:
            action = "c0cf310003" if operation == "disarm" else "c0cf510003"
            ack = await self.exchange(bytes.fromhex(action) + session, VOID, BOOL, CONTROL_STATUS)
            if ack.startswith(BOOL) and (len(ack) < 4 or ack[3] != 1):
                raise PanelError("The panel declined the alarm action")
            if state_base is not None:
                if not ack.startswith(CONTROL_STATUS):
                    ack = await self.exchange(bytes.fromhex("c0ce000003") + session, CONTROL_STATUS)
                if len(ack) != 5:
                    raise PanelError("The panel did not confirm arming")
                state = int.from_bytes(ack[3:], "big") - state_base
                if state in ARM_BLOCKS:
                    request, reason = ARM_BLOCKS[state]
                    blocked = ArmingBlocked(reason)
                    if self._titan_arming_issues:
                        await self._read_arm_issues(request, session, blocked)
                    raise blocked
                if state not in (4, 5):
                    raise PanelError("The panel did not confirm arming")
        finally:
            destroy = bytes.fromhex("c0cd000003") + session
            try:
                if blocked is None:
                    await self.exchange(destroy, VOID, BOOL)
                else:
                    await self.exchange(destroy, VOID, BOOL, timeout=DIAGNOSTIC_TIMEOUT, ignore=(SYSTEM_EVENT,))
            except PanelError:
                if blocked is not None:
                    blocked.session_usable = False
            if blocked is not None and not blocked.session_usable:
                self._authenticated = False
                await self.close()
