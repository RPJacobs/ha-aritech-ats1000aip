"""Monitoring station tests. No connection to a real alarm panel."""

import asyncio
from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

if find_spec("homeassistant"):
    from homeassistant.const import EntityCategory

    from custom_components.aritech_ats1000aip import event as events, pac as module
    from custom_components.aritech_ats1000aip.binary_sensor import ATSZone, PacBinary
    from custom_components.aritech_ats1000aip.sensor import LastReport, LastTest, SwitchReport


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
        self.dispatch = self.enterContext(patch.object(module, "async_dispatcher_send"))

    async def test_device_page_events_follow_reports_and_keep_area_routing(self):
        areas = [{"index": 1, "name": "Huisch"}, {"index": 2, "name": "Garage"}]
        entry = SimpleNamespace(runtime_data=SimpleNamespace(pac=self.pac), data={"areas": areas})
        add = MagicMock()
        await events.async_setup_entry(self.pac.hass, entry, add)
        general, house, garage = add.call_args.args[0]
        for entity in (general, house, garage):
            entity.async_write_ha_state = MagicMock()
        self.assertEqual(len({entity.unique_id for entity in (general, house, garage)}), 3)

        def deliver(hass, signal, *args):
            if signal == self.pac.report_signal:
                for entity in (general, house, garage):
                    entity._receive_report(*args)

        self.dispatch.side_effect = deliver
        await self.pac.receive(report("OP", account="BAD001"))
        await self.pac.receive(report("RP"))
        self.pac._offline()
        self.assertIsNone(general.state)
        self.assertIsNone(house.state)
        await self.pac.receive(report("OP", area="2"))
        self.assertEqual(garage.state_attributes["event_type"], "disarmed")
        self.assertIsNone(house.state)
        await self.pac.receive(report("CG"))
        self.assertEqual(house.state_attributes["event_type"], "part_armed")
        self.assertEqual(house.state_attributes["area_source"], "configured")
        self.assertEqual(general.state_attributes["event_type"], "switching")
        for code, kind in (("FA", "smoke"), ("FR", "smoke"), ("WA", "moisture"), ("AT", "power"), ("RS", "report")):
            await self.pac.receive(report(code))
            self.assertEqual(general.state_attributes["code"], code)
            self.assertEqual(general.state_attributes["event_type"], kind)
        prev = general.state
        await self.pac.receive(report("RS"))
        self.assertNotEqual(general.state, prev)
        self.pac.default_area = 0
        await self.pac.receive(report("OP"))
        self.assertIsNone(general.state_attributes["area"])
        self.assertEqual(house.state_attributes["code"], "CG")
        self.assertEqual(garage.state_attributes["code"], "OP")
        old_time = general.state
        await self.pac.receive(report("RP"))
        self.assertEqual(general.state, old_time)
        house.async_write_ha_state.assert_called_once()
        garage.async_write_ha_state.assert_called_once()

    async def test_pac_diagnostics_and_legacy_ids(self):
        area = {"index": 1, "name": "Huisch"}
        last = LastReport(self.pac, "log", "PAC laatste melding")
        switch = SwitchReport(self.pac, area)
        online = PacBinary(self.pac, "online", "connectivity", "PAC online")
        for entity in (last, switch, online, LastTest(self.pac, "test", "PAC laatste online-test")):
            self.assertEqual(entity.entity_category, EntityCategory.DIAGNOSTIC)
        self.assertEqual(last.unique_id, "test-pac-log")
        self.assertEqual(switch.unique_id, "test-pac-switch-1")
        self.assertFalse(last.entity_registry_enabled_default)
        self.assertFalse(switch.entity_registry_enabled_default)
        self.assertTrue(online.entity_registry_enabled_default)
        coordinator = MagicMock()
        coordinator.entry.data = {"serial": "test", "name": "Panel", "model": "ATS", "firmware": "1"}
        zone = ATSZone(coordinator, {"index": 1, "name": "Voordeur", "areas": [1]})
        self.assertIsNone(zone.entity_category)
        add = MagicMock()
        await events.async_setup_entry(self.pac.hass, SimpleNamespace(runtime_data=SimpleNamespace(pac=None)), add)
        add.assert_not_called()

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
