import unittest

from custom_components.aritech_ats1000aip.area import AreaState, AreaStatus
from custom_components.aritech_ats1000aip.framing import (
    MAX_FRAME, FrameError, FrameReader, checked_payload, crc16, frame,
)


class DriverTests(unittest.TestCase):
    def test_reference_checksum_and_byte_order(self):
        payload = b"123456789"
        self.assertEqual(crc16(payload), 0x4B37)
        self.assertEqual(checked_payload(payload + bytes.fromhex("4b37")), payload)
        with self.assertRaises(FrameError):
            checked_payload(payload + bytes.fromhex("374b"))

    def test_fragmented_and_concatenated_frames(self):
        packets = [bytes(range(256)), b"next"]
        stream = b"".join(frame(packet) for packet in packets)
        for split in range(len(stream) + 1):
            reader = FrameReader()
            self.assertEqual(reader.feed(stream[:split]) + reader.feed(stream[split:]), packets)

    def test_malformed_frames(self):
        for stream in (b"\x00", b"\xc0\xdb\xab", b"\xc0\xdb\xc0", b"\xc0" + b"x" * (MAX_FRAME + 1)):
            with self.subTest(stream=stream[:3]), self.assertRaises(FrameError):
                FrameReader().feed(stream)

    def test_missing_or_conflicting_flags_remain_unknown(self):
        self.assertIsNone(AreaStatus().state)
        self.assertIsNone(AreaStatus(full_set=True, unset=True).state)

    def test_reported_area_modes(self):
        for flag, expected in (("unset", AreaState.DISARMED), ("full_set", AreaState.ARMED_AWAY),
                               ("part_set_1", AreaState.ARMED_HOME), ("part_set_2", AreaState.ARMED_NIGHT)):
            with self.subTest(flag=flag):
                self.assertEqual(AreaStatus(**{flag: True}).state, expected)
        self.assertEqual(AreaStatus(exit_delay=True, unset=True).state, AreaState.ARMING)
        self.assertEqual(AreaStatus(alarm=True, full_set=True).state, AreaState.TRIGGERED)
