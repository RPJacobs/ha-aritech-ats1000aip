"""Stream framing and plaintext integrity checks for the ATS IP driver."""

END = 0xC0
ESC = 0xDB
ESCAPES = {0xDC: END, 0xDD: ESC}
MAX_FRAME = 65536


class FrameError(ValueError):
    """The peer sent an invalid frame."""


def crc16(payload: bytes) -> int:
    """Calculate CRC-16/MODBUS. ATS transmits the result most significant byte first."""
    value = 0xFFFF
    for byte in payload:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0xA001 if value & 1 else 0)
    return value


def checked_payload(packet: bytes) -> bytes:
    """Validate a decrypted message before decoding any of its fields."""
    if len(packet) < 3:
        raise FrameError("Missing message or checksum")
    payload = packet[:-2]
    if crc16(payload) != int.from_bytes(packet[-2:], "big"):
        raise FrameError("Checksum mismatch")
    return payload


def frame(packet: bytes) -> bytes:
    """Frame one wire packet after any required session encryption."""
    if not packet or len(packet) > MAX_FRAME:
        raise FrameError("Invalid packet size")
    escaped = packet.replace(b"\xdb", b"\xdb\xdd").replace(b"\xc0", b"\xdb\xdc")
    return b"\xc0" + escaped + b"\xc0"


class FrameReader:
    """Decode a SLIP stream across arbitrary TCP read boundaries."""

    def __init__(self):
        self._data = bytearray()
        self._started = False
        self._escaped = False

    def feed(self, chunk: bytes) -> list[bytes]:
        """Return all complete packets. Discard this reader on a framing error."""
        frames = []
        for byte in chunk:
            if byte == END:
                if self._escaped:
                    raise FrameError("Truncated escape")
                if self._data:
                    frames.append(bytes(self._data))
                    self._data.clear()
                self._started = True
                continue
            if not self._started:
                raise FrameError("Missing opening delimiter")
            if self._escaped:
                if byte not in ESCAPES:
                    raise FrameError("Invalid escape")
                byte = ESCAPES[byte]
                self._escaped = False
            elif byte == ESC:
                self._escaped = True
                continue
            if len(self._data) >= MAX_FRAME:
                raise FrameError("Frame exceeds the size limit")
            self._data.append(byte)
        return frames
