"""HA regression tests for setup and reconfiguration of panel credentials."""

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
        self.monitor.monitor_areas.return_value = [Area(1, "Gebied", None)]
        self.monitor.monitor_zones.return_value = [zone]
        self.open = self.enterContext(patch.object(config_flow.Client, "open", new_callable=AsyncMock))
        self.open.side_effect = [self.control, self.monitor]
        self.enterContext(patch.object(config_flow, "issue_registry"))

    async def test_setup_saves_the_entered_pin_only_as_monitoring_credentials(self):
        self.open.side_effect = [self.monitor]
        step = await self.flow.async_step_pin()
        self.assertEqual(step["step_id"], "pin")
        fields = {field.schema for field in step["data_schema"].schema}
        self.assertEqual(fields, {"pin", "save_monitor_pin"})

        receiver = await self.flow.async_step_pin({"pin": "0285", "save_monitor_pin": True})
        self.assertEqual(receiver["step_id"], "pac")
        defaults = receiver["data_schema"]({})
        self.assertEqual(defaults, {"enabled": False, "port": 12301, "account": "123456", "interval": 1, "area": "1"})
        result = await self.flow.async_step_pac({**defaults, "enabled": True})
        self.assertEqual(result["options"]["pac"], {
            "port": 12301, "account": "123456", "interval": 1, "area": 1, "ignore_timestamps": False,
        })

        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["data"]["monitor_pin"], "0285")
        self.assertEqual([zone["index"] for zone in result["data"]["zones"]], [1])
        self.assertEqual(result["data"]["areas"], [{"index": 1, "name": "Gebied", "rights": None}])
        self.open.assert_awaited_once()
        self.monitor.login.assert_awaited_once_with(self.flow._key, "0285", monitor_only=True)
        self.monitor.monitor_areas.assert_awaited_once()
        self.monitor.monitor_zones.assert_awaited_once()
        self.monitor.inventory.assert_not_awaited()
        self.monitor.close.assert_awaited_once()

    async def test_unchecked_setup_uses_the_pin_once_and_closes_the_session(self):
        self.open.side_effect = [self.control]

        receiver = await self.flow.async_step_pin({"pin": "0794", "save_monitor_pin": False})
        self.assertEqual(receiver["step_id"], "pac")
        self.assertEqual(self.flow.hass.data, {})
        result = await self.flow.async_step_pac(receiver["data_schema"]({}))
        self.assertEqual(result["options"], {})

        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["data"]["areas"], [{"index": 1, "name": "Gebied", "rights": 7}])
        self.assertNotIn("monitor_pin", result["data"])
        self.assertNotIn("0794", repr(result["data"]))
        self.assertEqual(result["data"]["zones"], [])
        self.open.assert_awaited_once()
        self.assertEqual(self.control.login.await_args.args, (self.flow._key, "0794"))
        self.assertFalse(self.control.login.await_args.kwargs.get("monitor_only"))
        self.control.inventory.assert_awaited_once()
        self.control.close.assert_awaited_once()

    async def test_receiver_retry_preserves_input_and_unassigned_area(self):
        self.open.side_effect = [self.control]
        self.control.inventory.return_value = ([Area(1, "Huisch", 7), Area(2, "Garage", 7)], [])
        step = await self.flow.async_step_pin({"pin": "0794"})
        self.assertEqual(step["data_schema"]({})["area"], "0")
        fields = {marker.schema: selector for marker, selector in step["data_schema"].schema.items()}
        self.assertEqual(fields["area"].config["translation_key"], "pac_area")
        self.assertEqual([o["value"] for o in fields["area"].config["options"]], ["0", "1", "2"])
        values = step["data_schema"]({"enabled": True, "port": 12302, "account": "00abc1"})
        other = SimpleNamespace(disabled_by=None, options={"pac": {"port": 12302}})
        entries = self.flow.hass.config_entries
        entries.async_entries.side_effect = lambda domain: [other] if domain == DOMAIN else []
        conflict = await self.flow.async_step_pac(values)
        self.assertEqual(conflict["errors"], {"port": "receiver_in_use"})
        self.assertEqual(conflict["data_schema"]({}), values)
        self.assertEqual(self.flow.hass.data, {})
        result = await self.flow.async_step_pac({**values, "port": 12303})
        self.assertEqual(result["options"]["pac"]["area"], 0)
        self.assertEqual(result["options"]["pac"]["account"], "00ABC1")
        self.open.assert_awaited_once()

    async def test_denied_monitoring_keeps_the_same_pin_form_and_closes_the_session(self):
        self.open.side_effect = [self.monitor]
        self.monitor.login.side_effect = PanelFault(2)

        denied = await self.flow.async_step_pin({"pin": "0285", "save_monitor_pin": True})

        self.assertEqual(denied["type"], "form")
        self.assertEqual(denied["step_id"], "pin")
        self.assertIn("base", denied["errors"])
        self.assertNotIn("0285", repr(denied))
        self.open.assert_awaited_once()
        self.monitor.close.assert_awaited_once()

    def reconfigure_entry(self):
        identity = self.flow._identity
        data = {
            "serial": identity.serial,
            "name": identity.name,
            "model": identity.model,
            "firmware": identity.firmware,
            "host": self.flow._host,
            "port": 32000,
            "key": self.flow._key,
            "monitor_pin": "0285",
            "areas": [{"index": 1, "name": "Gebied", "rights": 7}],
            "zones": [{"index": 5, "name": "Bestaande zone", "areas": [1]}],
        }
        entry = SimpleNamespace(entry_id="existing", unique_id=identity.serial, update_listeners=(), data=data)
        self.flow.context = {"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
        entries = self.flow.hass.config_entries
        entries.async_get_known_entry.return_value = entry
        entries.async_update_entry.return_value = False

        async def set_unique_id(serial):
            self.flow.context["unique_id"] = serial

        self.enterContext(patch.object(self.flow, "async_set_unique_id", side_effect=set_unique_id))
        return entry, entries

    async def test_reconfigure_displays_stored_key_and_keeps_unchanged_credentials(self):
        entry, _ = self.reconfigure_entry()
        entry.runtime_data = SimpleNamespace(async_disconnect=AsyncMock())
        step = await self.flow.async_step_reconfigure()
        entry.runtime_data.async_disconnect.assert_awaited_once()
        fields = step["data_schema"].schema
        key_field, selector = next((field, selector) for field, selector in fields.items() if field.schema == "key")
        self.assertEqual(step["step_id"], "reconfigure")
        self.assertEqual(key_field.default(), entry.data["key"])
        self.assertEqual(selector.config["type"], "text")
        self.assertEqual(selector.config["autocomplete"], "off")
        self.assertEqual({field.schema for field in fields}, {"host", "port", "key"})
        invalid = await self.flow.async_step_reconfigure({
            "host": entry.data["host"], "port": entry.data["port"], "key": "wrong autofill",
        })
        self.assertEqual(invalid["errors"], {"key": "invalid_key"})
        self.assertNotIn("wrong autofill", repr(invalid))
        result = await self.flow.async_step_reconfigure({"host": entry.data["host"], "port": entry.data["port"]})
        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertEqual(entry.data["monitor_pin"], "0285")
        self.open.assert_not_awaited()

    async def test_changed_connection_reuses_read_only_pin_without_operation_pin(self):
        entry, entries = self.reconfigure_entry()
        probe = AsyncMock()
        probe.identify.return_value = self.flow._identity
        self.open.side_effect = [probe, self.monitor]
        updated_key = "2" * 24

        result = await self.flow.async_step_reconfigure({"host": "192.0.2.2", "port": 32000, "key": updated_key})

        self.assertEqual(result["reason"], "reconfigure_successful")
        self.monitor.login.assert_awaited_once_with(updated_key, "0285", monitor_only=True)
        self.monitor.close.assert_awaited_once()
        self.control.login.assert_not_awaited()
        replacement = entries.async_update_entry.call_args.kwargs["data"]
        self.assertEqual(replacement["host"], "192.0.2.2")
        self.assertEqual(replacement["key"], updated_key)
        self.assertEqual(replacement["monitor_pin"], entry.data["monitor_pin"])
        self.assertEqual([zone["index"] for zone in replacement["zones"]], [1])

    async def test_failed_monitoring_validation_can_use_transient_operation_pin(self):
        entry, entries = self.reconfigure_entry()
        probe = AsyncMock()
        probe.identify.return_value = self.flow._identity
        self.monitor.login.side_effect = PanelFault(2)
        self.open.side_effect = [probe, self.monitor, self.control]

        step = await self.flow.async_step_reconfigure({"host": entry.data["host"], "port": 32100})
        self.assertEqual(step["step_id"], "pin")
        fields = step["data_schema"].schema
        self.assertEqual({field.schema for field in fields}, {"pin"})
        selector = next(iter(fields.values()))
        self.assertEqual(selector.config["type"], "password")
        self.assertEqual(selector.config["autocomplete"], "one-time-code")

        result = await self.flow.async_step_pin({"pin": "0794"})

        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertEqual(self.control.login.await_args.args, (entry.data["key"], "0794"))
        self.assertFalse(self.control.login.await_args.kwargs.get("monitor_only"))
        replacement = entries.async_update_entry.call_args.kwargs["data"]
        self.assertEqual(replacement["port"], 32100)
        self.assertEqual(replacement["monitor_pin"], entry.data["monitor_pin"])
        self.assertEqual(replacement["zones"], entry.data["zones"])
        self.assertNotIn("0794", repr(replacement))
