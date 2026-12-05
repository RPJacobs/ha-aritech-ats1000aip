"""Verify native zone roles and conservative detector-name hints."""

from importlib.util import find_spec
import unittest

if find_spec("homeassistant"):
    from homeassistant.components.binary_sensor import BinarySensorDeviceClass as DeviceClass

    from custom_components.aritech_ats1000aip.zone_device_class import zone_device_class


@unittest.skipUnless(find_spec("homeassistant"), "Requires Home Assistant")
class ZoneDeviceClassTests(unittest.TestCase):
    def test_specific_panel_roles_take_precedence(self):
        for zone_type, name, expected in (
            (4, "Overloop", DeviceClass.SMOKE),
            (4, "Raam zolder", DeviceClass.SMOKE),
            (7, "PIR hal", DeviceClass.TAMPER),
            (12, "Verbinding", DeviceClass.PROBLEM),
            (13, "Vluchtweg", DeviceClass.DOOR),
            (14, "Netspanning", DeviceClass.PROBLEM),
            (15, "Accu", DeviceClass.PROBLEM),
        ):
            with self.subTest(zone_type=zone_type, name=name):
                self.assertEqual(zone_device_class(zone_type, name), expected)

    def test_fire_inputs_use_explicit_heat_or_call_point_hints(self):
        self.assertEqual(zone_device_class(4, "Hittemelder keuken"), DeviceClass.HEAT)
        self.assertEqual(zone_device_class(4, "Handbrandmelder gang"), DeviceClass.SAFETY)
        self.assertEqual(zone_device_class(4, "Rook/Hittemelder"), DeviceClass.SAFETY)

    def test_general_roles_and_old_entries_use_clear_detector_names(self):
        for zone_type, name, expected in (
            (None, "Voordeur", DeviceClass.DOOR),
            (2, "ACHTERDEUR", DeviceClass.DOOR),
            (1, "PIR woonkamer", DeviceClass.MOTION),
            (None, "PIR1 kelder", DeviceClass.MOTION),
            (3, "Raam slaapkamer", DeviceClass.WINDOW),
            (1, "Garage door", DeviceClass.GARAGE_DOOR),
            (6, "Rookmelder keuken", DeviceClass.SMOKE),
            (11, "CO-melder", DeviceClass.CO),
            (11, "Waterlek kelder", DeviceClass.MOISTURE),
            (18, "Glasbreuk", DeviceClass.GLASS_BREAK),
        ):
            with self.subTest(zone_type=zone_type, name=name):
                self.assertEqual(zone_device_class(zone_type, name), expected)

    def test_room_names_multiple_meanings_and_unknown_roles_are_generic(self):
        for zone_type, name in (
            (1, "Woonkamer"),
            (2, "Garage"),
            (3, "Raam/deur"),
            (11, "Waterpomp"),
            (None, "Piramide"),
            (11, "CO2 detector"),
            (99, "Voordeur"),
            (None, "Brandweer"),
            (None, "Sabel"),
            (None, "Garderobe"),
            (None, "Kelder"),
            (None, "Overloop"),
        ):
            with self.subTest(zone_type=zone_type, name=name):
                self.assertIsNone(zone_device_class(zone_type, name))

    def test_panel_labels_without_zone_type(self):
        for name, expected in (
            ("brand woonkamer", DeviceClass.SMOKE),
            ("brand overloop", DeviceClass.SMOKE),
            ("brand kelder", DeviceClass.SMOKE),
            ("brand werkkamer", DeviceClass.SMOKE),
            ("paniek 1", DeviceClass.SAFETY),
            ("paniek 2", DeviceClass.SAFETY),
            ("paniek 3", DeviceClass.SAFETY),
            ("sab flitser", DeviceClass.TAMPER),
            ("Brand hittemelder", DeviceClass.HEAT),
            ("Brand handbrandmelder", DeviceClass.SAFETY),
            ("Brand deur", DeviceClass.DOOR),
        ):
            with self.subTest(name=name):
                self.assertEqual(zone_device_class(None, name), expected)
