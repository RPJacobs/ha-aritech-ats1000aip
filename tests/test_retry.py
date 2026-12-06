"""HA regression tests for retrying from the alarm entity and live area labels."""

import asyncio
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, call, patch

from custom_components.aritech_ats1000aip.area import AreaState

if find_spec("homeassistant"):
    from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
    from custom_components.aritech_ats1000aip import alarm_control_panel, binary_sensor, coordinator, sensor
    from custom_components.aritech_ats1000aip.protocol import (
        ArmIssue,
        ArmingBlocked,
        PanelError,
        PanelFault,
    )


@unittest.skipUnless(find_spec("homeassistant"), "Requires Home Assistant")
class RetryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.entry = MagicMock(entry_id="entry", pref_disable_polling=True, data={
            "serial": "test", "host": "example.invalid", "port": 32000, "key": "test",
            "model": "Test", "name": "Panel", "firmware": "test",
            "areas": [{"index": 1, "name": "Old", "rights": 7}], "zones": [],
        })
        hass = MagicMock(loop=asyncio.get_running_loop(), is_stopping=False)
        hass.config_entries.flow.async_progress_by_handler.return_value = []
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
        client.zone_types.return_value = {}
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

    def transport_error(self):
        error = PanelError("Invalid or missing ATS response")
        error.__cause__ = asyncio.TimeoutError()
        return error

    async def test_home_retries_transient_preflight_login_and_sends_one_command(self):
        previous, transient, ready = self.client(), self.client(), self.client(AreaState.ARMED_HOME)
        self.coord.client = previous
        transient.login.side_effect = self.transport_error()
        self.open.side_effect = [transient, ready]
        pause = self.enterContext(patch.object(coordinator.asyncio, "sleep", new_callable=AsyncMock))

        await self.alarm.async_alarm_arm_home("4321")

        previous.close.assert_awaited_once()
        transient.close.assert_awaited_once()
        previous.command.assert_not_awaited()
        transient.command.assert_not_awaited()
        ready.command.assert_awaited_once_with(1, "home")
        self.assertEqual(self.open.await_count, 2)
        self.assertEqual(pause.await_count, 2)
        pause.assert_awaited_with(coordinator.CONTROL_SESSION_RELEASE_DELAY)
        self.assertEqual(self.alarm.alarm_state.value, "armed_home")

    async def test_home_reports_login_failure_after_one_retry(self):
        first, second = self.client(), self.client()
        first.login.side_effect = self.transport_error()
        second.login.side_effect = self.transport_error()
        self.open.side_effect = [first, second]
        pause = self.enterContext(patch.object(coordinator.asyncio, "sleep", new_callable=AsyncMock))

        with self.assertRaisesRegex(HomeAssistantError, "Aanmelden bij de centrale mislukt.*geen alarmopdracht verstuurd"):
            await self.alarm.async_alarm_arm_home("4321")

        self.assertEqual(self.open.await_count, 2)
        pause.assert_awaited_once_with(coordinator.CONTROL_SESSION_RELEASE_DELAY)
        for client in (first, second):
            client.command.assert_not_awaited()
            client.close.assert_awaited_once()

    async def test_home_succeeds_when_optional_area_names_are_unavailable(self):
        client = self.client(AreaState.ARMED_HOME)
        client.area_names.side_effect = self.transport_error()
        self.open.return_value = client

        await self.alarm.async_alarm_arm_home("4321")

        self.open.assert_awaited_once()
        client.command.assert_awaited_once_with(1, "home")
        self.assertLess(client.mock_calls.index(call.command(1, "home")),
                        client.mock_calls.index(call.area_state(1)))
        self.assertLess(client.mock_calls.index(call.area_state(1)), client.mock_calls.index(call.area_names()))
        client.close.assert_awaited_once()
        self.assertEqual(self.alarm.alarm_state.value, "armed_home")
        self.assertEqual(self.alarm.name, "Old")
        self.notify.async_create.assert_not_called()

    async def test_rejected_operation_pin_is_not_retried(self):
        denied = self.client()
        denied.login.side_effect = PanelFault(6)
        self.open.return_value = denied

        with self.assertRaisesRegex(HomeAssistantError, "Aanmelden.*centrale.*pincode geweigerd"):
            await self.alarm.async_alarm_arm_home("4321")

        self.open.assert_awaited_once()
        denied.command.assert_not_awaited()
        denied.close.assert_awaited_once()

    async def test_without_monitor_reuses_confirmed_state_without_a_connection(self):
        confirmed = coordinator.Snapshot({1: AreaState.ARMED_HOME}, {})
        self.coord.async_set_updated_data(confirmed)
        self.assertEqual(await self.coord._async_update_data(), confirmed)
        self.open.assert_not_awaited()

    async def test_uncertain_reply_is_never_replayed(self):
        client = self.client()
        self.open.return_value = client
        client.command.side_effect = self.transport_error()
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
        self.assertEqual(self.notify.async_create.call_args.args[-2:], ("Aritech · New", "aritech_ats1000aip_entry_area_1"))

    async def test_blocked_arm_reports_zone_names_from_entry_and_current_session(self):
        self.entry.data["zones"] = [{"index": 2, "name": "Voordeur", "areas": [1]}]
        client = self.client(AreaState.DISARMED)
        client.area_names.return_value = {1: "Huisch"}
        client.zone_names.return_value = {6: "Kelderraam"}
        client.command.side_effect = ArmingBlocked(
            "Actieve zones verhinderen het inschakelen.",
            issues=(
                ArmIssue(2, "ZoneNames", "Zone 2", "Open of actief"),
                ArmIssue(6, "ZoneNames", "Zone 6", "Open of actief"),
                ArmIssue(9, "ZoneNames", "Zone 9", "Open of actief"),
            ),
            complete=True,
        )
        self.open.return_value = client

        with self.assertRaises(HomeAssistantError) as error:
            await self.alarm.async_alarm_arm_away("4321")

        message = str(error.exception)
        for detail in ("Actieve zones", "Voordeur", "Kelderraam", "Zone 9", "Open of actief"):
            self.assertIn(detail, message)
        self.open.assert_awaited_once()
        client.command.assert_awaited_once_with(1, "away")
        client.zone_names.assert_awaited_once()
        self.assertCountEqual(client.zone_names.await_args.args[0], [6, 9])
        self.notify.async_create.assert_called_once_with(
            self.coord.hass, message, "Aritech · Huisch", "aritech_ats1000aip_entry_area_1"
        )
        self.notify.async_dismiss.assert_not_called()

    async def test_blocked_arm_keeps_partial_reason_when_area_status_read_fails(self):
        self.entry.data["areas"][0]["name"] = "Huisch"
        self.entry.data["zones"] = [{"index": 2, "name": "Voordeur", "areas": [1]}]
        client = self.client()
        client.area_names.return_value = {1: "Huisch"}
        client.area_state.side_effect = self.transport_error()
        client.command.side_effect = ArmingBlocked(
            "Actieve zones verhinderen het inschakelen.",
            issues=(ArmIssue(2, "ZoneNames", "Zone 2", "Open of actief"),),
            complete=False,
        )
        self.open.return_value = client

        with self.assertRaises(HomeAssistantError) as error:
            await self.alarm.async_alarm_arm_away("4321")

        message = str(error.exception)
        self.assertIn("Actieve zones", message)
        self.assertIn("Voordeur", message)
        self.assertRegex(message, r"(?i)onvolledig|niet volledig|geen volledige")
        self.open.assert_awaited_once()
        client.command.assert_awaited_once_with(1, "away")
        client.zone_names.assert_not_awaited()
        client.close.assert_awaited_once()
        self.notify.async_create.assert_called_once_with(
            self.coord.hass, message, "Aritech · Huisch", "aritech_ats1000aip_entry_area_1"
        )

    async def test_blocked_arm_keeps_reason_when_rejection_invalidates_session(self):
        client = self.client()
        client.command.side_effect = ArmingBlocked(
            "Actieve zones verhinderen het inschakelen.",
            issues=(ArmIssue(2, "ZoneNames", "Zone 2", "Open of actief"),),
            complete=False,
            session_usable=False,
        )
        self.open.return_value = client

        with self.assertRaisesRegex(HomeAssistantError, r"(?s)Actieve zones.*Zone 2"):
            await self.alarm.async_alarm_arm_away("4321")

        self.open.assert_awaited_once()
        client.command.assert_awaited_once_with(1, "away")
        client.zone_names.assert_not_awaited()
        client.area_names.assert_not_awaited()
        client.area_state.assert_not_awaited()
        client.close.assert_awaited_once()

    async def test_acknowledged_disarm_rechecks_stale_area_state_without_another_command(self):
        client = self.client()
        client.area_state.side_effect = [AreaState.ARMED_AWAY, AreaState.DISARMED]
        self.open.return_value = client
        pause = self.enterContext(patch.object(coordinator.asyncio, "sleep", new_callable=AsyncMock))

        await self.alarm.async_alarm_disarm("4321")

        self.open.assert_awaited_once()
        client.command.assert_awaited_once_with(1, "disarm")
        self.assertEqual(client.area_state.await_args_list, [call(1), call(1)])
        pause.assert_awaited_once_with(0.25)
        self.assertEqual(self.alarm.alarm_state.value, "disarmed")
        self.notify.async_create.assert_not_called()
        self.notify.async_dismiss.assert_called_once()

    async def test_invalid_pin_does_not_open_connection(self):
        with self.assertRaisesRegex(HomeAssistantError, "viercijferige"):
            await self.alarm.async_alarm_disarm("x")
        self.open.assert_not_awaited()
        self.assertTrue(self.alarm.available)

    def monitor(self):
        self.entry.data = {
            **self.entry.data, "monitor_pin": "0987",
            "zones": [{"index": 2, "name": "Door", "areas": [1]}],
        }
        return coordinator.Coordinator(self.coord.hass, self.entry, None)

    async def test_monitor_uses_one_read_only_connection_and_polls_every_second(self):
        monitor = self.monitor()
        client = self.client(AreaState.DISARMED)
        client.read_zone_states.side_effect = [{2: False}, {2: True}, {2: False}, {2: True}]
        self.open.return_value = client
        clock = self.enterContext(patch.object(coordinator, "monotonic"))

        self.assertEqual(monitor.update_interval.total_seconds(), 1)
        measurements = [(200, False, None), (201, True, 201), (202, False, 201), (220, True, 220)]
        for now, active, last_active in measurements:
            clock.return_value = now
            self.assertEqual((await monitor._async_update_data()).zones, {2: active})
            self.assertEqual(monitor.last_zone_activity.get(2), last_active)
        self.open.assert_awaited_once_with("example.invalid", 32000)
        client.login.assert_awaited_once_with("test", "0987", monitor_only=True)
        self.assertEqual(client.read_zone_states.await_args_list, [call([2])] * 4)
        client.zone_types.assert_awaited_once_with([2])
        client.command.assert_not_awaited()

    async def test_diagnostics_keep_last_complete_zone_read_across_connection_loss(self):
        monitor = self.monitor()
        self.entry.runtime_data = monitor
        self.entry.data["zones"].append({"index": 3, "name": "Motion", "areas": [1]})
        monitor.pac = MagicMock(entry=self.entry, last_test=None)
        add_entities = Mock()
        await sensor.async_setup_entry(monitor.hass, self.entry, add_entities)
        connection, last_read, pac_test, *_ = add_entities.call_args.args[0]
        self.assertEqual(connection.device_info, pac_test.device_info)
        self.assertEqual(last_read.device_info, pac_test.device_info)
        self.assertEqual(connection.entity_category, pac_test.entity_category)
        self.assertIsNone(connection.native_value)
        self.assertIsNone(last_read.native_value)

        client, recovered = self.client(), self.client()
        client.read_zone_states.side_effect = [
            {2: False, 3: False}, {2: True, 3: None}, {2: True, 3: False}, self.transport_error(),
        ]
        recovered.read_zone_states.return_value = {2: False, 3: True}
        self.open.side_effect = [client, recovered]
        clock = self.enterContext(patch.object(coordinator, "monotonic", return_value=200))
        utcnow = self.enterContext(patch.object(coordinator.dt_util, "utcnow"))
        write_state = self.enterContext(patch.object(last_read, "async_write_ha_state"))
        monitor.async_add_listener(last_read._handle_coordinator_update)
        start = datetime(2026, 12, 6, 9, tzinfo=timezone.utc)
        utcnow.return_value = start

        await monitor.async_refresh()
        self.assertEqual(connection.native_value, "connected")
        self.assertEqual(last_read.native_value, start)
        utcnow.return_value += timedelta(seconds=1)
        await monitor.async_refresh()
        self.assertEqual(monitor.last_zone_read_at, start)

        utcnow.return_value += timedelta(seconds=1)
        await monitor.async_refresh()
        self.assertEqual(monitor.last_zone_read_at, start + timedelta(seconds=2))
        self.assertEqual(last_read.native_value, start)
        write_state.assert_called_once()

        monitor.pac.last_test = start + timedelta(seconds=3)
        await monitor.async_refresh()
        self.assertEqual(connection.native_value, "disconnected")
        self.assertTrue(connection.available)
        self.assertTrue(last_read.available)
        self.assertEqual(last_read.native_value, start + timedelta(seconds=2))
        self.assertEqual(pac_test.native_value, start + timedelta(seconds=3))

        clock.return_value += 3
        utcnow.return_value += timedelta(seconds=4)
        await monitor.async_refresh()
        self.assertEqual(connection.native_value, "connected")
        self.assertEqual(last_read.native_value, start + timedelta(seconds=6))

        utcnow.return_value += timedelta(minutes=1)
        await monitor.async_refresh()
        self.assertEqual(last_read.native_value, start + timedelta(seconds=66))

    async def test_connection_diagnostics_stays_on_demand_without_monitor_pin(self):
        self.entry.runtime_data = self.coord
        add_entities = Mock()
        await sensor.async_setup_entry(self.coord.hass, self.entry, add_entities)
        connection, = add_entities.call_args.args[0]
        self.assertEqual(connection.native_value, "on_demand")
        await self.coord.async_refresh()
        self.assertEqual(connection.native_value, "on_demand")
        self.open.assert_not_awaited()

    async def test_zone_type_is_persisted_and_used_after_update(self):
        monitor = self.monitor()
        client = self.client(AreaState.DISARMED)
        client.read_zone_states.return_value = {2: True}
        client.zone_types.return_value = {2: 4}
        self.open.return_value = client
        zone = binary_sensor.ATSZone(monitor, self.entry.data["zones"][0])
        zone.registry_entry = None
        self.assertEqual(zone.device_class, "door")

        with patch.object(zone, "async_write_ha_state"):
            monitor.async_add_listener(zone._handle_coordinator_update)
            monitor.async_set_updated_data(await monitor._async_update_data())
        self.assertTrue(zone.is_on)
        self.assertEqual(zone.device_class, "smoke")
        self.assertEqual(zone.extra_state_attributes["ats_zone_type"], 4)
        self.assertEqual(self.entry.data["zones"][0]["zone_type"], 4)
        self.assertEqual(zone.unique_id, "test-zone-2")

    async def test_zone_type_transport_error_keeps_successful_status_read(self):
        monitor = self.monitor()
        client = self.client(AreaState.DISARMED)
        client.read_zone_states.return_value = {2: True}
        client.zone_types.side_effect = self.transport_error()
        self.open.return_value = client

        snapshot = await monitor._async_update_data()
        self.assertEqual(snapshot.zones, {2: True})
        self.assertEqual(snapshot.areas[1], AreaState.DISARMED)
        client.close.assert_awaited_once()
        self.assertIsNone(monitor.client)
        self.assertNotIn("zone_type", self.entry.data["zones"][0])

    async def test_reconfigure_disconnects_and_monitoring_resumes_after_flow_ends(self):
        monitor = self.monitor()
        original, resumed = self.client(), self.client()
        original.read_zone_states.return_value = {2: False}
        resumed.read_zone_states.return_value = {2: True}
        self.open.side_effect = [original, resumed]
        active = monitor.hass.config_entries.flow.async_progress_by_handler

        self.assertEqual((await monitor._async_update_data()).zones, {2: False})
        self.assertEqual(monitor.panel_connection, "connected")
        active.return_value = [{"flow_id": "reconfigure-panel"}]
        await monitor.async_disconnect()

        original.close.assert_awaited_once()
        self.assertEqual(monitor.data, coordinator.Snapshot({}, {}))
        self.assertEqual(await monitor._async_update_data(), coordinator.Snapshot({}, {}))
        self.assertEqual(monitor.panel_connection, "paused")
        self.open.assert_awaited_once()
        active.assert_called_with(
            coordinator.DOMAIN,
            include_uninitialized=True,
            match_context={"source": "reconfigure", "entry_id": self.entry.entry_id},
        )

        active.return_value = []
        self.assertEqual((await monitor._async_update_data()).zones, {2: True})
        self.assertEqual(monitor.panel_connection, "connected")
        resumed.login.assert_awaited_once_with("test", "0987", monitor_only=True)

    async def test_maintenance_closes_monitor_and_blocks_direct_connections_until_resume(self):
        monitor = self.monitor()
        original, resumed = self.client(), self.client()
        original.read_zone_states.return_value = {2: False}
        resumed.read_zone_states.return_value = {2: True}
        self.open.side_effect = [original, resumed]
        self.addAsyncCleanup(monitor.close)

        await monitor.async_refresh()
        await monitor.async_pause_for_maintenance()
        await monitor.async_pause_for_maintenance()

        original.close.assert_awaited_once()
        self.assertTrue(monitor.maintenance_paused)
        self.assertEqual(monitor.panel_connection, "paused")
        self.assertEqual(monitor.data, coordinator.Snapshot({}, {}))
        self.assertEqual(await monitor._async_update_data(), coordinator.Snapshot({}, {}))
        with self.assertRaisesRegex(HomeAssistantError, "installateursonderhoud"):
            await monitor.operate(1, "away", "4321")
        original.command.assert_not_awaited()
        self.open.assert_awaited_once()

        await monitor.async_resume_from_maintenance()

        self.assertFalse(monitor.maintenance_paused)
        self.assertEqual((await monitor._async_update_data()).zones, {2: True})
        self.assertEqual(monitor.panel_connection, "connected")
        resumed.login.assert_awaited_once_with("test", "0987", monitor_only=True)

    async def test_maintenance_timeout_resumes_and_stale_timeout_preserves_new_pause(self):
        self.addAsyncCleanup(self.coord.close)
        direct = self.client()
        self.coord.client = direct
        tasks = []

        def create_task(coro):
            task = asyncio.create_task(coro)
            tasks.append(task)
            return task

        self.coord.hass.async_create_task.side_effect = create_task
        async def wait_for_timeout():
            while not tasks:
                await asyncio.sleep(0)
            await tasks[0]

        with patch.object(coordinator, "MAINTENANCE_DURATION", timedelta(0)):
            await self.coord.async_pause_for_maintenance()
            first_timer = self.coord._maintenance_timer
            await asyncio.wait_for(wait_for_timeout(), 1)
        direct.close.assert_awaited_once()
        self.assertFalse(self.coord.maintenance_paused)
        self.assertEqual(self.coord.panel_connection, "on_demand")

        await self.coord.async_pause_for_maintenance()
        await self.coord.async_resume_from_maintenance(timer=first_timer)
        self.assertTrue(self.coord.maintenance_paused)
        self.assertEqual(self.coord.panel_connection, "paused")
        self.open.assert_not_awaited()

    async def test_monitor_code_never_switches_the_alarm(self):
        monitor = self.monitor()
        client = self.client()
        client.read_zone_states.return_value = {2: False}
        self.open.return_value = client
        await monitor._async_update_data()

        for operation, code in (("away", None), ("home", "0987"), ("night", "0987"), ("disarm", "0987")):
            with self.assertRaises(HomeAssistantError):
                await monitor.operate(1, operation, code)
        self.open.assert_awaited_once()
        client.command.assert_not_awaited()
        client.close.assert_not_awaited()
        self.assertIs(monitor.client, client)

    async def test_control_waits_for_poll_then_reauthenticates_and_restores_monitoring(self):
        monitor = self.monitor()
        first, control, next_monitor = self.client(), self.client(), self.client()
        poll_started, poll_complete = asyncio.Event(), asyncio.Event()

        async def read_zones(_indices):
            poll_started.set()
            await poll_complete.wait()
            return {2: True}

        first.read_zone_states.side_effect = read_zones
        control.zone_types.return_value = {2: 2}
        next_monitor.read_zone_states.return_value = {2: False}
        self.open.side_effect = [first, control, next_monitor]

        poll = asyncio.create_task(monitor._async_update_data())
        await poll_started.wait()
        arm = asyncio.create_task(monitor.operate(1, "away", "4321"))
        await asyncio.sleep(0)
        self.open.assert_awaited_once()
        self.assertFalse(arm.done())
        poll_complete.set()
        await poll
        await arm

        self.assertEqual(monitor.panel_connection, "connected")
        first.close.assert_awaited_once()
        first.command.assert_not_awaited()
        control.login.assert_awaited_once_with("test", "4321", monitor_only=False)
        control.command.assert_awaited_once_with(1, "away")
        control.read_zone_states.assert_not_awaited()
        control.zone_types.assert_awaited_once_with([2])
        control.close.assert_awaited_once()
        self.assertEqual(self.entry.data["zones"][0]["zone_type"], 2)
        self.assertEqual(monitor.data.areas[1], AreaState.ARMED_AWAY)
        self.assertIsNone(monitor.client)

        self.assertEqual((await monitor._async_update_data()).zones, {2: False})
        next_monitor.login.assert_awaited_once_with("test", "0987", monitor_only=True)

    async def test_rejected_monitor_pin_does_not_retry_until_reconfigured(self):
        monitor, client = self.monitor(), self.client()
        client.login.side_effect = PanelFault(6)
        self.open.return_value = client
        for _ in range(2):
            with self.assertRaisesRegex(coordinator.UpdateFailed, "weigert de monitorpincode"):
                await monitor._async_update_data()
        self.open.assert_awaited_once()
        client.close.assert_awaited_once()

    async def test_alarm_operation_does_not_extend_unpolled_zone_activity(self):
        monitor = self.monitor()
        polling, control = self.client(AreaState.DISARMED), self.client()
        polling.read_zone_states.return_value = {2: True}
        self.open.side_effect = [polling, control]
        clock = self.enterContext(patch.object(coordinator, "monotonic", return_value=200))
        self.enterContext(patch.object(coordinator.asyncio, "sleep", new_callable=AsyncMock))

        monitor.async_set_updated_data(await monitor._async_update_data())
        self.assertEqual(monitor.last_zone_activity, {2: 200})
        clock.return_value = 220
        await monitor.operate(1, "away", "4321")

        self.assertEqual(monitor.data.zones, {2: True})
        self.assertEqual(monitor.last_zone_activity, {2: 200})
        control.read_zone_states.assert_not_awaited()

    async def test_busy_panel_allows_a_delayed_monitor_reconnect(self):
        monitor, busy, client = self.monitor(), self.client(), self.client()
        busy.login.side_effect = PanelFault(2)
        client.read_zone_states.return_value = {2: True}
        self.open.side_effect = [busy, client]
        clock = self.enterContext(patch.object(coordinator, "monotonic", return_value=200))

        for now in (200, 202):
            clock.return_value = now
            with self.assertRaisesRegex(coordinator.UpdateFailed, "centrale is bezet"):
                await monitor._async_update_data()
        self.open.assert_awaited_once()
        busy.close.assert_awaited_once()
        clock.return_value = 203
        self.assertEqual((await monitor._async_update_data()).zones, {2: True})

    async def test_cancelled_poll_closes_monitor_session(self):
        monitor, client = self.monitor(), self.client()
        client.read_zone_states.side_effect = asyncio.CancelledError
        self.open.return_value = client

        with self.assertRaises(asyncio.CancelledError):
            await monitor._async_update_data()
        client.close.assert_awaited_once()
        self.assertIsNone(monitor.client)

    async def test_connection_errors_allow_a_delayed_monitor_reconnect(self):
        monitor, client = self.monitor(), self.client()
        client.read_zone_states.return_value = {2: True}
        self.open.side_effect = [PanelError("Unreachable"), client]
        clock = self.enterContext(patch.object(coordinator, "monotonic", return_value=200))

        for _ in range(2):
            with self.assertRaises(coordinator.UpdateFailed):
                await monitor._async_update_data()
        self.open.assert_awaited_once()

        clock.return_value = 203
        self.assertEqual((await monitor._async_update_data()).zones, {2: True})
        self.assertEqual(self.open.await_count, 2)

    async def test_without_monitor_pin_keeps_pac_and_disables_legacy_zone(self):
        self.entry.data["zones"] = [{"index": 2, "name": "Door", "areas": [1]}]
        self.entry.runtime_data = self.coord
        self.coord.pac = MagicMock()
        registry = self.enterContext(patch.object(binary_sensor.er, "async_get")).return_value
        zone = SimpleNamespace(platform=binary_sensor.DOMAIN, domain="binary_sensor",
                               unique_id="test-zone-2", disabled_by=None, entity_id="binary_sensor.door")
        self.enterContext(patch.object(binary_sensor.er, "async_entries_for_config_entry", return_value=[zone]))
        add_entities = Mock()

        await binary_sensor.async_setup_entry(self.coord.hass, self.entry, add_entities)

        entities = add_entities.call_args.args[0]
        self.assertTrue(entities)
        self.assertTrue(all(isinstance(entity, binary_sensor.PacBinary) for entity in entities))
        registry.async_update_entity.assert_called_once_with(
            "binary_sensor.door", disabled_by=binary_sensor.er.RegistryEntryDisabler.INTEGRATION
        )
        self.assertEqual((await self.coord._async_update_data()).zones, {})
        self.open.assert_not_awaited()

    async def test_alarm_actions_require_a_code_even_with_a_ha_default_code(self):
        self.alarm.registry_entry.options = {
            "alarm_control_panel": {"default_code": "1230", "other_option": True}
        }
        self.alarm.async_registry_entry_updated()
        self.registry.async_update_entity_options.assert_called_once_with(
            self.alarm.entity_id, "alarm_control_panel", {"other_option": True}
        )
        for action in (self.alarm.async_handle_alarm_arm_away,
                       self.alarm.async_handle_alarm_arm_home,
                       self.alarm.async_handle_alarm_arm_night):
            with self.assertRaises(ServiceValidationError):
                await action()
        with self.assertRaisesRegex(HomeAssistantError, "viercijferige"):
            await self.alarm.async_handle_alarm_disarm()
        self.open.assert_not_awaited()
