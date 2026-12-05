"""Monitoring station tests. No connection to a real alarm panel."""

import asyncio
from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

if find_spec("homeassistant"):
    from custom_components.aritech_ats1000aip import pac as module


def report(code, message="", account="ABC123", area=None):
    return SimpleNamespace(
        account=account, code=code, message=message, ri=area, partition=None,
        timestamp=None, sequence="0012", sia_code=None, id=None, message_type="OH",
        extended_data=None,
    )


@unittest.skipUnless(find_spec("homeassistant"), "Requires Home Assistant")
class PacTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        hass = MagicMock(loop=asyncio.get_running_loop())
        entry = SimpleNamespace(entry_id="entry", data={"host": "127.0.0.1", "serial": "test"})
        self.pac = module.Pac(hass, entry, {"account": "ABC123", "port": 0, "interval": 1, "area": 1})
        self.addAsyncCleanup(self.pac.close)
        self.enterContext(patch.object(module, "async_dispatcher_send"))

    async def test_real_test_only_and_offline(self):
        await self.pac.receive(report("OP", "006*'Example'NM"))
        self.assertIsNone(self.pac.online)
        self.assertEqual(self.pac.switches[1]["names"], ["Example"])
        await self.pac.receive(report("RP"))
        self.assertTrue(self.pac.online)
        self.assertEqual(self.pac.last_event["code"], "OP")
        self.assertEqual(self.pac.area_states[1], "disarmed")
        self.pac._offline()
        self.assertFalse(self.pac.online)
        await self.pac.receive(report("RP"))
        self.assertFalse(self.pac.area_states)
        self.assertEqual(self.pac.switches[1]["state"], "Uitgeschakeld")

    async def test_partition_routing_and_sia_names(self):
        await self.pac.receive(report("CG", "006*'Example'NM", area="2"))
        self.assertNotIn(1, self.pac.switches)
        self.assertEqual(self.pac.switches[2]["area_source"], "panel")
        self.assertEqual(self.pac.switches[2]["state"], "Deels ingeschakeld")
        self.assertIsNone(self.pac.area_states[2])
        self.assertEqual(self.pac.hass.bus.async_fire.call_args.args[0], "sia_event_0_ABC123")

    async def test_reject_other_account_and_keep_last_switch(self):
        await self.pac.receive(report("RP", account="BAD001"))
        self.assertIsNone(self.pac.last_test)
        await self.pac.receive(report("CL"))
        await self.pac.receive(report("RS"))
        self.assertEqual(self.pac.last_event["code"], "RS")
        self.assertEqual(self.pac.switches[1]["code"], "CL")

    async def test_exclusive_socket_closes_and_can_be_rebound(self):
        await self.pac.start()
        self.assertIsNotNone(self.pac._server)
        port = self.pac._server.sockets[0].getsockname()[1]
        with self.assertRaises(OSError):
            await asyncio.start_server(asyncio.sleep, "127.0.0.1", port, reuse_port=False)
        await self.pac.close()
        server = await asyncio.start_server(asyncio.sleep, "127.0.0.1", port, reuse_port=False)
        server.close()
        await server.wait_closed()
