"""HA regression tests for retrying from the alarm entity and live area labels."""

import asyncio
from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

if find_spec("homeassistant"):
    from homeassistant.exceptions import HomeAssistantError
    from custom_components.aritech_ats1000aip import alarm_control_panel, coordinator
    from custom_components.aritech_ats1000aip.area import AreaState
    from custom_components.aritech_ats1000aip.protocol import PanelError


@unittest.skipUnless(find_spec("homeassistant"), "Requires Home Assistant")
class RetryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.entry = MagicMock(entry_id="entry", pref_disable_polling=True, data={
            "serial": "test", "host": "example.invalid", "port": 32000, "key": "test",
            "model": "Test", "name": "Panel", "firmware": "test",
            "areas": [{"index": 1, "name": "Old", "rights": 7}], "zones": [],
        })
        hass = MagicMock(loop=asyncio.get_running_loop(), is_stopping=False)
        hass.config_entries.async_update_entry.side_effect = (
            lambda entry, *, data: setattr(entry, "data", data)
        )
        self.coord = coordinator.Coordinator(hass, self.entry, None)
        self.alarm = alarm_control_panel.ATSAlarm(self.coord, self.entry.data["areas"][0])
        self.alarm.entity_id = "alarm_control_panel.old"
        self.alarm.hass = hass
        self.alarm.registry_entry = MagicMock(name="existing_registry_entry")
        self.registry = self.enterContext(patch.object(alarm_control_panel.er, "async_get")).return_value
        self.enterContext(patch.object(self.alarm, "async_write_ha_state"))
        self.notify = self.enterContext(patch.object(coordinator, "persistent_notification"))
        self.open = self.enterContext(patch.object(coordinator.Client, "open", new_callable=AsyncMock))
        self.coord.async_add_listener(self.alarm._handle_coordinator_update)

    def client(self, state=AreaState.ARMED_AWAY):
        client = AsyncMock()
        client.login.return_value = SimpleNamespace(serial="test")
        client.area_names.return_value = {1: "New"}
        client.area_state.return_value = state
        return client

    async def test_login_error_then_success_on_same_entity(self):
        first, second = self.client(), self.client()
        first.login.side_effect = PanelError("No reply")
        self.open.side_effect = [first, second]
        self.assertEqual(self.alarm.name, "Old")
        with self.assertRaisesRegex(HomeAssistantError, "geen alarmopdracht verstuurd"):
            await self.alarm.async_alarm_arm_away("4321")
        self.assertTrue(self.alarm.available)
        self.assertIsNone(self.alarm.alarm_state)
        first.command.assert_not_awaited()
        first.close.assert_awaited_once()
        self.notify.async_create.assert_called_once()

        await self.alarm.async_alarm_arm_away("4321")
        second.login.assert_awaited_once()
        second.command.assert_awaited_once_with(1, "away")
        self.assertEqual(self.alarm.alarm_state.value, "armed_away")
        self.assertEqual(self.alarm.name, "New")
        self.assertEqual(self.entry.data["areas"][0]["name"], "New")
        self.registry.async_update_entity.assert_called_once_with(
            "alarm_control_panel.old", original_name="New"
        )
        self.notify.async_dismiss.assert_called_once()
        self.assertEqual(self.notify.async_create.call_args.args[-1],
                         self.notify.async_dismiss.call_args.args[-1])

    async def test_uncertain_reply_is_never_replayed(self):
        client = self.client()
        self.open.return_value = client
        client.command.side_effect = PanelError("No confirmation")
        client.area_state.side_effect = PanelError("Disconnected")
        with self.assertRaisesRegex(HomeAssistantError, "Controleer de stand"):
            await self.alarm.async_alarm_arm_away("4321")
        client.command.assert_awaited_once_with(1, "away")
        self.assertTrue(self.alarm.available)
        self.assertIsNone(self.alarm.alarm_state)
        self.notify.async_create.assert_called_once()

    async def test_names_checked_each_action_without_repeated_registry_writes(self):
        first, second = self.client(), self.client(AreaState.DISARMED)
        self.open.side_effect = [first, second]
        await self.alarm.async_alarm_arm_away("4321")
        await self.alarm.async_alarm_disarm("4321")
        first.area_names.assert_awaited_once()
        second.area_names.assert_awaited_once()
        self.registry.async_update_entity.assert_called_once()
        self.assertEqual(self.alarm.alarm_state.value, "disarmed")

    async def test_declined_command_still_reports_failure_and_updates_name(self):
        client = self.client()
        self.open.return_value = client
        client.command.side_effect = PanelError("Declined")
        with self.assertRaisesRegex(HomeAssistantError, "niet bevestigd"):
            await self.alarm.async_alarm_arm_away("4321")
        self.assertEqual(self.alarm.name, "New")
        self.notify.async_dismiss.assert_not_called()
        self.notify.async_create.assert_called_once()

    async def test_invalid_pin_does_not_open_connection(self):
        with self.assertRaisesRegex(HomeAssistantError, "viercijferige"):
            await self.alarm.async_alarm_disarm("x")
        self.open.assert_not_awaited()
        self.assertTrue(self.alarm.available)
