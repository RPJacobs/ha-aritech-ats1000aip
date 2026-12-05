"""HA regression tests for storing and removing a dedicated monitoring PIN."""

from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

if find_spec("homeassistant"):
    from homeassistant import config_entries

    from custom_components.aritech_ats1000aip import config_flow
    from custom_components.aritech_ats1000aip.const import DOMAIN
    from custom_components.aritech_ats1000aip.protocol import Area, Identity, PanelFault, Zone


@unittest.skipUnless(find_spec("homeassistant"), "Requires Home Assistant")
class ConfigFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.flow = config_flow.ConfigFlow()
        self.flow.hass = SimpleNamespace(data={}, config_entries=MagicMock())
        self.flow.flow_id = "test_flow"
        self.flow.handler = DOMAIN
        self.flow.context = {"source": "user"}
        self.flow._host = "192.0.2.1"
        self.flow._key = "1" * 24
        self.flow._identity = Identity("Test", "ATS1000AIP", "MR_026", "abcdef123456")
        zone = Zone(1, "Voorzijde", (1,))
        self.control = AsyncMock()
        self.control.login.return_value = self.flow._identity
        self.control.inventory.return_value = ([Area(1, "Gebied", 7)], [zone, Zone(2, "Overig", (1,))])
        self.monitor = AsyncMock()
        self.monitor.login.return_value = self.flow._identity
        self.monitor.monitor_zones.return_value = [zone]
        self.open = self.enterContext(patch.object(config_flow.Client, "open", new_callable=AsyncMock))
        self.open.side_effect = [self.control, self.monitor]
        self.enterContext(patch.object(config_flow, "issue_registry"))

    async def test_store_only_readable_zones_and_separate_monitor_pin(self):
        step = await self.flow.async_step_pin({"pin": "0794", "save_monitor_pin": True})
        self.assertEqual(step["step_id"], "monitor_pin")
        self.control.close.assert_awaited_once()
        duplicate = await self.flow.async_step_monitor_pin({"monitor_pin": "0794"})
        self.assertEqual(duplicate["errors"], {"monitor_pin": "separate_monitor_pin"})
        self.open.assert_awaited_once()

        result = await self.flow.async_step_monitor_pin({"monitor_pin": "0285"})
        self.assertEqual(result["data"]["monitor_pin"], "0285")
        self.assertEqual([zone["index"] for zone in result["data"]["zones"]], [1])
        self.assertNotIn("0794", repr(result["data"]))
        self.monitor.login.assert_awaited_once_with(self.flow._key, "0285", monitor_only=True)
        self.monitor.close.assert_awaited_once()

    async def test_denied_monitoring_can_be_skipped(self):
        await self.flow.async_step_pin({"pin": "0794", "save_monitor_pin": True})
        self.monitor.login.side_effect = PanelFault(2)
        denied = await self.flow.async_step_monitor_pin({"monitor_pin": "0285"})
        self.assertEqual(denied["errors"], {"base": "monitor_access_denied"})
        self.monitor.close.assert_awaited_once()
        result = await self.flow.async_step_monitor_pin({})
        self.assertNotIn("monitor_pin", result["data"])
        self.assertEqual(result["data"]["zones"], [])

    async def test_reconfigure_disabling_monitoring_removes_stored_pin(self):
        entry = SimpleNamespace(entry_id="existing", update_listeners=(), data={"monitor_pin": "0285"})
        self.flow.context = {"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
        entries = self.flow.hass.config_entries
        entries.async_get_known_entry.return_value = entry
        result = await self.flow.async_step_pin({"pin": "0794", "save_monitor_pin": False})
        self.assertEqual(result["reason"], "reconfigure_successful")
        replacement = entries.async_update_entry.call_args.kwargs["data"]
        self.assertNotIn("monitor_pin", replacement)
        self.assertEqual(replacement["zones"], [])
        self.monitor.login.assert_not_awaited()
