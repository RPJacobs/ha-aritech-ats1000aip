"""Exercise the native driver against a local simulated ATS connection."""

import asyncio
import unittest
from unittest.mock import AsyncMock, call, patch

from custom_components.aritech_ats1000aip.area import AreaState
from custom_components.aritech_ats1000aip.framing import checked_payload, crc16, frame, FrameReader
from custom_components.aritech_ats1000aip.protocol import (
    Area, ArmingBlocked, ArmIssue, Client, PanelError, PanelFault, Zone, crypt, panel_key,
)

KEY = "246824682468246824682468"
PIN = "2468"
SERIAL = bytes.fromhex("abcdef123456")
VOID = bytes.fromhex("a00000")
BOOL_OK = bytes.fromhex("a0000101")


def identified():
    packet = bytearray(67)
    packet[:4] = bytes.fromhex("a0085010")
    packet[4:13] = b"Testpanel"
    packet[21:31] = b"ATS1000AIP"
    packet[38:52] = b"MR_026.026.014"
    packet[55:67] = SERIAL.hex().encode()
    return bytes(packet)


def names(kind: int, name: bytes, index: int = 1):
    return bytes([0xA0, 0x19, kind]) + index.to_bytes(2, "big") + bytes([16]) + name.ljust(16, b"\0")


def zone_record(index: int, zone_type: int, length: int) -> bytes:
    header = bytes.fromhex("a00801") + index.to_bytes(2, "big") + bytes([16])
    return header + bytes(16) + bytes([zone_type, 1]) + bytes(length - 24)


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def run_panel(
        self, revoke=False, zone_mask_denied=False, monitor=False, arm_mode="away",
        *, blocked_status=None, issue_frames=(), late_issue_reply=None,
    ):
        errors = []
        blocked = None
        completed = asyncio.Event()
        actions = [
            ("c003500000", identified()),
            ("c003500000", identified()),
            ("c0f0010009", bytes.fromhex("a00009") + b"remotek1" + bytes(8)),
            ("c0f0010000", VOID),
            ("c006060b060100010101010a" + PIN.encode().hex(), VOID),
            ("c01a020000", bytes.fromhex("a01b0201")),
            ("c0180200030001", names(2, b"House")),
            ("c0c80000030001", bytes.fromhex("a02002000107000000")),
            ("c01a010000", bytes.fromhex("a01b0101")),
            ("c0180100030001", names(1, b"Front door")),
            ("c0030100030001", zone_record(1, 2, 65)),
            ("c0cb0200030001", bytes.fromhex("a03102000104") + bytes(9)),
            ("c0cb0100030001", bytes.fromhex("a0310100010100")),
            ("c0c80000030001", bytes.fromhex("a020020001") + (b"\x00" if revoke else b"\x07") + bytes(3)),
        ]
        if monitor:
            actions = actions[:4] + [
                ("c006060b060000000101000a" + PIN.encode().hex(), VOID),
                ("c01a020000", bytes.fromhex("a01b020f")),
                ("c0180200030001", names(2, b"House") + b"Gebied 2".ljust(16, b"\0")
                 + bytes(16) + b"Restricted".ljust(16, b"\0")),
                ("c0cb0200030001", bytes.fromhex("a03102000104") + bytes(9)),
                ("c0cb0200030002", bytes.fromhex("a03102000204") + bytes(9)),
                ("c0cb0200030003", bytes.fromhex("a03102000301") + bytes(9)),
                ("c0cb0200030004", bytes.fromhex("f000000002")),
                ("c01a010000", bytes.fromhex("a01b0103")),
                ("c0180100030001", names(1, b"Front door") + b"Restricted".ljust(16, b"\0")),
            ]
            if zone_mask_denied:
                actions[-2:] = [
                    ("c01a010000", bytes.fromhex("f000000002")),
                    ("c0180100030001", bytes.fromhex("f000000002")),
                    ("c0180100030101", bytes.fromhex("f000000002")),
                ]
            actions.append(("c0cb0100030001", bytes.fromhex("a0310100010100")))
            if not zone_mask_denied:
                actions.append(("c0cb0100030002", bytes.fromhex("f000000002")))
            actions.extend([
                ("c0cb0100030003", bytes.fromhex("a0310100030000")),
                ("c0ca010000", bytes.fromhex("a0300101")),
                ("c0cb0100030001", bytes.fromhex("a0310100010000")),
                ("c0ca010000", bytes.fromhex("a0300100")),
                ("c0ca010000", bytes.fromhex("f000000002")),
                ("c0cb0100030001", bytes.fromhex("a0310100010100")),
                ("c0cb0100030003", bytes.fromhex("f000000002")),
                ("c0cb0100030001", bytes.fromhex("a0310100010100")),
                ("c0cb0100030003", bytes.fromhex("a0310100030100")),
            ])
        elif zone_mask_denied:
            # This firmware rejects getValid.Zones but allows paging its name blocks.
            actions[8] = ("c01a010000", bytes.fromhex("f00000ffff"))
            actions[10:10] = [
                ("c0180100030002", bytes.fromhex("f00000ffff")),
                ("c0180100030101", bytes.fromhex("f00000ffff")),
            ]
        if not revoke and not monitor:
            opcode, status = {"away": ("05", "01"), "home": ("04", "02"), "night": ("10", "")}[arm_mode]
            actions.extend([
                ("c0cc" + opcode + "00040100", bytes.fromhex("a000030102")),
                ("c0cf5100030102", BOOL_OK if blocked_status is None else bytes.fromhex("a02000" + blocked_status)),
            ])
            if blocked_status is None:
                actions.extend([
                    ("c0ce0000030102", bytes.fromhex("a02000" + opcode + "04")),
                    ("c0cd0000030102", VOID),
                    ("c0cb0200030001", bytes.fromhex("a031020001" + status) + bytes(9)),
                    ("c0c80000030001", bytes.fromhex("a02002000107000000")),
                    ("c0cc0300040100", bytes.fromhex("a000030304")),
                    ("c0cf3100030304", BOOL_OK),
                    ("c0cd0000030304", VOID),
                ])
            else:
                actions.extend(issue_frames)
                actions.append(("c0cd0000030102", (late_issue_reply, VOID) if late_issue_reply else VOID))
                if late_issue_reply is None:
                    actions.append(("c0cb0200030001", bytes.fromhex("a03102000104") + bytes(9)))
        if late_issue_reply is None:
            actions.append(("c00f060000", VOID))

        async def mock(reader, writer):
            parser = FrameReader()
            position = 0
            key = None
            try:
                while position < len(actions):
                    chunk = await reader.read(1024)
                    if not chunk:
                        raise AssertionError("Client closed before completing the mock sequence")
                    for packet in parser.feed(chunk):
                        if position == 2:
                            key = panel_key(KEY)
                        raw = crypt(key, packet[:8], SERIAL, packet[8:]) if key else packet
                        request = checked_payload(raw)
                        prefix, response = actions[position]
                        self.assertTrue(request.hex().startswith(prefix), f"Wrong ATS request at step {position}")
                        if position == 2:
                            local_part = request[5:13]
                        if response is not None:
                            for reply in response if isinstance(response, tuple) else (response,):
                                raw = reply + crc16(reply).to_bytes(2, "big")
                                nonce = b"12345678"
                                packet = nonce + crypt(key, nonce, SERIAL, raw) if key else raw
                                writer.write(frame(packet))
                            await writer.drain()
                        if position == 3:
                            key = local_part + b"remotek1"
                        position += 1
            except Exception as err:
                errors.append(err)
            finally:
                writer.close()
                await writer.wait_closed()
                completed.set()

        server = await asyncio.start_server(mock, "127.0.0.1", 0)
        async with server:
            client = await Client.open("127.0.0.1", server.sockets[0].getsockname()[1])
            try:
                identity = await client.login(KEY, PIN, monitor_only=monitor)
                self.assertEqual(identity.model, "ATS1000AIP")
                if monitor:
                    known = [Zone(1, "Door from setup", (1,), 2), Zone(3, "Garage", (2,), 1)]
                    areas = await client.monitor_areas(known if zone_mask_denied else ())
                    expected = [Area(1, "House", None), Area(3, "Area 3", None)]
                    if zone_mask_denied:
                        expected.insert(1, Area(2, "Gebied 2", None))
                    self.assertEqual(areas, expected)
                    zones = await client.monitor_zones(known)
                    first_name = known[0].name if zone_mask_denied else "Front door"
                    self.assertEqual(zones, [Zone(1, first_name, (1,), 2), known[1]])
                    self.assertEqual(await client.read_zone_states([1, 3]), {1: False, 3: False})
                    self.assertEqual(await client.read_zone_states([1, 3]), {1: False, 3: False})
                    self.assertEqual(await client.read_zone_states([1, 3]), {1: True, 3: None})
                    self.assertEqual(await client.read_zone_states([1, 3]), {1: True, 3: True})
                    with self.assertRaisesRegex(PanelError, "control session"):
                        await client.command(1, "disarm")
                else:
                    areas, zones = await client.inventory()
                    self.assertEqual((areas[0].name, areas[0].rights), ("House", 7))
                    self.assertEqual(zones, [Zone(1, "Front door", (1,), 2)])
                    self.assertEqual(await client.area_state(1), AreaState.DISARMED)
                    self.assertTrue(await client.zone_active(1))
                    if revoke:
                        with self.assertRaisesRegex(PanelError, "no permission"):
                            await client.command(1, "away")
                    elif blocked_status is not None:
                        with self.assertRaises(ArmingBlocked) as raised:
                            await client.command(1, arm_mode)
                        blocked = raised.exception
                        self.assertEqual(blocked.session_usable, late_issue_reply is None)
                        if blocked.session_usable:
                            self.assertEqual(await client.area_state(1), AreaState.DISARMED)
                        else:
                            self.assertTrue(client._writer.is_closing())
                    else:
                        await client.command(1, arm_mode)
                        expected_state = AreaState.ARMED_HOME if arm_mode == "home" else AreaState.ARMED_AWAY
                        self.assertEqual(await client.area_state(1), expected_state)
                        await client.command(1, "disarm")
            finally:
                await client.close()
            await asyncio.wait_for(completed.wait(), 2)
        if errors:
            raise errors[0]
        return blocked

    async def test_login_read_arm_and_disarm(self):
        await self.run_panel()

    async def test_home_partial_set_and_returned_state(self):
        await self.run_panel(arm_mode="home")

    async def test_rights_are_rechecked_before_command(self):
        await self.run_panel(revoke=True)

    async def test_blocked_home_reads_zone_numbers_and_deduplicates_events(self):
        zone7 = bytes.fromhex("a0200101010100040000010007001f")
        zone12 = bytes.fromhex("a020010102010004000001000c001f")
        blocked = await self.run_panel(arm_mode="home", blocked_status="0402", issue_frames=[
            ("c0cf552100010200", zone7),
            ("c0cf552100010201", zone7),
            ("c0cf552100010201", zone12),
            ("c0cf552100010201", VOID),
        ])
        self.assertIn("actieve zones", blocked.reason)
        self.assertTrue(blocked.complete)
        self.assertEqual(blocked.issues, (
            ArmIssue(7, "ZoneNames", "Zone 7", "Open of actief"),
            ArmIssue(12, "ZoneNames", "Zone 12", "Open of actief"),
        ))

    async def test_blocked_night_keeps_partial_hardware_faults_after_refusal(self):
        battery = bytes.fromhex("a02001010401000100000400020013")
        blocked = await self.run_panel(arm_mode="night", blocked_status="1001", issue_frames=[
            ("c0cf522100010200", battery),
            ("c0cf522100010201", bytes.fromhex("f000000002")),
        ])
        self.assertIn("storing", blocked.reason)
        self.assertFalse(blocked.complete)
        self.assertEqual(blocked.issues, (ArmIssue(2, "DGPNames", "Uitbreidingsmodule 2", "Accustoring"),))

    async def test_blocked_away_ignores_late_issue_during_context_cleanup_and_closes(self):
        late = bytes.fromhex("a02001010501000000000100040023")
        blocked = await self.run_panel(blocked_status="0503", issue_frames=[
            ("c0cf572100010200", None),
        ], late_issue_reply=late)
        self.assertIn("overbrugde zones", blocked.reason)
        self.assertFalse(blocked.complete)
        self.assertEqual(blocked.issues, ())

    async def test_targeted_zone_names_reuse_blocks_and_limit_sparse_reads(self):
        client = Client(None, None)
        responses = [
            names(1, b"Voordeur", 7) + b"Raam".ljust(16, b"\0"),
            PanelFault(2),
            names(1, b"Schuur", 257),
        ]
        with patch.object(client, "exchange", AsyncMock(side_effect=responses)) as exchange:
            self.assertEqual(await client.zone_names([7, 8, 24, 257, 368, 0, 129]), {
                7: "Voordeur", 8: "Raam", 257: "Schuur",
            })
        self.assertEqual(exchange.await_args_list, [
            call(bytes.fromhex("c018010003") + index.to_bytes(2, "big"), bytes.fromhex("a01901"), timeout=1.0)
            for index in (7, 24, 257)
        ])

    async def test_names_are_read_when_zone_mask_is_unsupported(self):
        await self.run_panel(zone_mask_denied=True)

    async def test_monitor_profile_polls_zone_changes_without_alarm_control(self):
        await self.run_panel(monitor=True)

    async def test_monitor_uses_setup_inventory_when_zone_names_are_denied(self):
        await self.run_panel(monitor=True, zone_mask_denied=True)

    async def test_zone_type_lookup_skips_unavailable_records(self):
        client = Client(None, None)
        responses = [
            zone_record(1, 4, 51),
            PanelFault(2),
            zone_record(7, 7, 65),
            bytes.fromhex("a00801000410"),
            zone_record(5, 0, 65),
            zone_record(6, 13, 65),
        ]
        with patch.object(client, "exchange", AsyncMock(side_effect=responses)) as exchange:
            self.assertEqual(await client.zone_types(range(1, 7)), {1: 4, 6: 13})
        exchange.assert_has_awaits([
            call(bytes.fromhex("c003010003") + index.to_bytes(2, "big"), bytes.fromhex("a00801"))
            for index in range(1, 7)
        ])

    async def test_zone_type_lookup_surfaces_connection_errors(self):
        client = Client(None, None)
        error = PanelError("The ATS panel closed the connection")
        with patch.object(client, "exchange", AsyncMock(side_effect=error)):
            with self.assertRaises(PanelError) as raised:
                await client.zone_types([1])
        self.assertIs(raised.exception, error)

    def test_key_derivation_against_existing_driver_vector(self):
        self.assertEqual(panel_key(KEY).hex(), "6ac552467a8772806ac552467a877280")
