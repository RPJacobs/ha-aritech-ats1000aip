"""Verify that motion stays on until 30 seconds after the last active sample."""

from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

if find_spec("homeassistant"):
    from custom_components.aritech_ats1000aip import binary_sensor, coordinator


@unittest.skipUnless(find_spec("homeassistant"), "Requires Home Assistant")
class ZoneMotionTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.enterContext(patch.object(binary_sensor, "monotonic", side_effect=lambda: self.now))
        self.coordinator = SimpleNamespace(
            data=None, last_update_success=True, last_zone_activity={}, zone_types={},
            entry=SimpleNamespace(data={
                "serial": "test", "name": "Panel", "model": "ATS", "firmware": "1",
            }),
        )
        self.zone = binary_sensor.ATSZone(
            self.coordinator, {"index": 1, "name": "Woonkamer", "areas": [1]}
        )
        self.zone.hass = SimpleNamespace(loop=Mock())
        self.zone.registry_entry = SimpleNamespace(device_class="motion")
        self.enterContext(patch.object(self.zone, "async_write_ha_state"))

    def observe(self, active):
        self.coordinator.data = coordinator.Snapshot({}, {1: active})
        if active is True:
            self.coordinator.last_zone_activity[1] = self.now
        self.zone._handle_coordinator_update()

    def test_motion_override_restarts_hold_and_expires_without_another_poll(self):
        self.observe(True)
        self.now = 101
        self.observe(False)
        self.assertTrue(self.zone.is_on)
        self.assertIsNone(self.zone.device_class)
        first_timer = self.zone._motion_expiry
        delay, _ = self.zone.hass.loop.call_later.call_args.args
        self.assertEqual(delay, 29)

        self.now = 120
        self.observe(True)
        first_timer.cancel.assert_called_once()
        self.zone.hass.loop.call_later.return_value = Mock()
        self.now = 121
        self.observe(False)
        delay, expire = self.zone.hass.loop.call_later.call_args.args
        self.assertEqual(delay, 29)

        self.now = 130
        self.observe(False)
        self.assertTrue(self.zone.is_on)
        self.assertEqual(self.zone.hass.loop.call_later.call_count, 2)

        self.now = 150
        self.zone.async_write_ha_state.reset_mock()
        expire()
        self.assertFalse(self.zone.is_on)
        self.zone.async_write_ha_state.assert_called_once()

    def test_non_motion_and_unknown_states_are_not_held(self):
        self.observe(True)
        self.now = 101
        self.observe(False)
        self.assertTrue(self.zone.is_on)
        timer = self.zone._motion_expiry

        self.observe(None)
        self.assertIsNone(self.zone.is_on)
        self.assertFalse(self.zone.available)
        timer.cancel.assert_called_once()

        self.zone.registry_entry.device_class = "light"
        self.observe(False)
        self.assertFalse(self.zone.is_on)
        self.assertTrue(self.zone.available)
        self.zone.hass.loop.call_later.assert_called_once()
