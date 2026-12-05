"""Exercise the zone monitoring options without contacting a panel."""

from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

if find_spec("homeassistant"):
    from homeassistant.data_entry_flow import FlowResultType

    from custom_components.aritech_ats1000aip import config_flow
    from custom_components.aritech_ats1000aip.protocol import PanelFault, Zone


@unittest.skipUnless(find_spec("homeassistant"), "Requires Home Assistant")
class MonitorOptionsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.data = {
            "serial": "abcdef123456", "host": "192.0.2.1", "port": 32000,
            "key": "1" * 24, "monitor_pin": "0987", "areas": [{"index": 1, "name": "Area"}],
            "zones": [{"index": 1, "name": "Zone", "areas": [1]}],
        }
        self.entry = SimpleNamespace(entry_id="entry", data=self.data, options={"pac": {"port": 12301}})
        self.entries = MagicMock()
        self.entries.async_get_known_entry.return_value = self.entry
        self.entries.async_entries.return_value = []
        self.entries.async_update_entry.return_value = True
        self.flow = config_flow.IntegrationOptions()
        self.flow.hass = SimpleNamespace(config_entries=self.entries)
        self.flow.flow_id = "test_flow"
        self.flow.handler = self.entry.entry_id
        self.read = self.enterContext(patch.object(config_flow, "read_monitor_zones", new_callable=AsyncMock))
        self.read.return_value = [Zone(2, "Readable", (1,))]

    async def test_configure_menu_keeps_pac_and_monitoring_hides_saved_pin(self):
        menu = await self.flow.async_step_init()
        self.assertEqual(menu["type"], FlowResultType.MENU)
        self.assertEqual(menu["menu_options"], ["monitoring", "pac"])
        self.assertEqual((await self.flow.async_step_pac())["step_id"], "pac")

        form = await self.flow.async_step_monitoring()
        self.assertEqual(form["step_id"], "monitoring")
        fields = {marker.schema: (marker, selector) for marker, selector in form["data_schema"].schema.items()}
        self.assertEqual(set(fields), {"enabled", "monitor_pin"})
        self.assertTrue(fields["enabled"][0].default())
        self.assertEqual(fields["monitor_pin"][1].config["autocomplete"], "one-time-code")
        self.assertNotIn("0987", repr(form))

    async def test_editing_receiver_preserves_existing_values_and_other_options(self):
        current = {"port": 32123, "account": "000ABC", "area": 0, "interval": 3, "key": "x" * 16}
        self.entry.options = {"pac": current, "other": 1}
        self.entries.async_entries.side_effect = lambda domain: [self.entry] if domain == config_flow.DOMAIN else []
        form = await self.flow.async_step_pac()
        values = form["data_schema"]({})
        self.assertEqual(values, {"enabled": True, "port": 32123, "account": "000ABC", "area": "0", "interval": 3})
        result = await self.flow.async_step_pac({**values, "area": "1"})
        self.assertEqual(result["data"], {"pac": {**current, "area": 1, "ignore_timestamps": False}, "other": 1})
        result = await self.flow.async_step_pac({**values, "enabled": False})
        self.assertEqual(result["data"], {"other": 1})

    async def test_save_uses_existing_connection_and_preserves_pac_options(self):
        result = await self.flow.async_step_monitoring({"enabled": True, "monitor_pin": "0285"})
        self.assertEqual(result["reason"], "monitoring_saved")
        self.read.assert_awaited_once()
        panel_data, pin, hints = self.read.await_args.args
        self.assertEqual((panel_data, pin, list(hints)), (self.data, "0285", [Zone(1, "Zone", (1,))]))
        self.assertEqual(self.read.await_args.kwargs, {"entry": self.entry})
        self.entries.async_update_entry.assert_called_once_with(
            self.entry,
            data={**self.data, "monitor_pin": "0285", "zones": [{"index": 2, "name": "Readable", "areas": (1,)}]},
        )
        self.entries.async_schedule_reload.assert_called_once_with(self.entry.entry_id)
        self.assertEqual(self.entry.options, {"pac": {"port": 12301}})

    async def test_disabling_removes_the_pin_without_authenticating(self):
        result = await self.flow.async_step_monitoring({"enabled": False})
        self.assertEqual(result["reason"], "monitoring_saved")
        data = self.entries.async_update_entry.call_args.kwargs["data"]
        self.assertNotIn("monitor_pin", data)
        self.assertEqual(data["zones"], [])
        self.entries.async_schedule_reload.assert_called_once_with(self.entry.entry_id)
        self.read.assert_not_awaited()

    def test_existing_zone_type_survives_monitoring_configuration(self):
        stored = [{"index": 1, "name": "Brand hal", "areas": (1,), "zone_type": 4}]
        hints = config_flow.monitor_zone_hints({"zones": stored})
        self.assertEqual(hints, [Zone(1, "Brand hal", (1,), 4)])
        self.assertEqual(config_flow.stored_zones(hints), stored)

    async def test_blank_pin_keeps_existing_setting(self):
        result = await self.flow.async_step_monitoring({"enabled": True})
        self.assertEqual(result["reason"], "monitoring_saved")
        self.read.assert_not_awaited()
        self.entries.async_update_entry.assert_not_called()
        self.entries.async_schedule_reload.assert_not_called()

    async def test_monitor_validation_does_not_overwrite_new_connection_settings(self):
        async def change_connection(*args, **kwargs):
            self.entry.data = {**self.data, "key": "2" * 24}
            return self.read.return_value

        self.read.side_effect = change_connection
        result = await self.flow.async_step_monitoring({"enabled": True, "monitor_pin": "0285"})
        self.assertEqual(result["errors"], {"base": "connection_changed"})
        self.entries.async_update_entry.assert_not_called()
        self.entries.async_schedule_reload.assert_not_called()

    async def test_invalid_or_unusable_pin_does_not_replace_existing_setting(self):
        result = await self.flow.async_step_monitoring({"enabled": True, "monitor_pin": "browser autofill"})
        self.assertEqual(result["errors"], {"monitor_pin": "invalid_pin"})
        self.read.assert_not_awaited()

        self.read.side_effect = PanelFault(2)
        result = await self.flow.async_step_monitoring({"enabled": True, "monitor_pin": "0285"})
        self.assertEqual(result["errors"], {"base": "monitor_access_denied"})

        self.read.side_effect = None
        self.read.return_value = []
        result = await self.flow.async_step_monitoring({"enabled": True, "monitor_pin": "0285"})
        self.assertEqual(result["errors"], {"base": "no_monitor_zones"})
        self.entries.async_update_entry.assert_not_called()
        self.entries.async_schedule_reload.assert_not_called()
