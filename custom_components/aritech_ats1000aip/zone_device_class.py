"""Translate Aritech input roles and explicit detector names to HA classes."""

import re

from homeassistant.components.binary_sensor import BinarySensorDeviceClass


# Aritech input types describe how the panel reacts. General-purpose roles
# such as Alarm and Entry/Exit do not identify the physical detector.
_ROLE_CLASSES = {
    5: BinarySensorDeviceClass.SAFETY,  # Panic
    7: BinarySensorDeviceClass.TAMPER,
    10: BinarySensorDeviceClass.SAFETY,  # Medical
    12: BinarySensorDeviceClass.PROBLEM,  # Transmission path fault
    13: BinarySensorDeviceClass.DOOR,  # Fire door
    14: BinarySensorDeviceClass.PROBLEM,  # Auxiliary mains fault
    15: BinarySensorDeviceClass.PROBLEM,  # Auxiliary battery fault
}
_NAME_BASED_TYPES = frozenset({None, 1, 2, 3, 6, 8, 11, 18})
_FIRE_NAME = re.compile(r"\bbrand(?:melder|alarm)?\b", re.IGNORECASE)

_DETECTOR_NAMES = tuple(
    (device_class, re.compile(rf"\b(?:{pattern})\b", re.IGNORECASE))
    for device_class, pattern in (
        (
            BinarySensorDeviceClass.DOOR,
            r"(?:voor|achter|zij|tuin|schuur|buiten|binnen|brand)?deur|deurcontact|door",
        ),
        (BinarySensorDeviceClass.GARAGE_DOOR, r"garage(?:deur|poort|\s+(?:deur|poort|door))"),
        (BinarySensorDeviceClass.WINDOW, r"(?:dak)?raam|raamcontact|venster|window(?:\s+contact)?"),
        (BinarySensorDeviceClass.MOTION, r"pir[0-9]*|beweging(?:s(?:melder|sensor|detector))?|motion"),
        (
            BinarySensorDeviceClass.HEAT,
            r"hitte(?:melder|sensor|detector)?|warmte(?:melder|sensor|detector)|heat\s+(?:detector|alarm|sensor)",
        ),
        (BinarySensorDeviceClass.SMOKE, r"rook(?:melder|sensor|detector)?|smoke"),
        (
            BinarySensorDeviceClass.SAFETY,
            r"hand(?:brand)?melder|branddrukknop|manual\s+call\s+point|pull\s+station"
            r"|paniek(?:knop|alarm)?|panic(?:\s+(?:button|alarm))?",
        ),
        (
            BinarySensorDeviceClass.CO,
            r"koolmonoxide(?:melder|sensor|detector)?|co(?:\s*(?:melder|sensor|detector|alarm))?|carbon\s+monoxide",
        ),
        (
            BinarySensorDeviceClass.MOISTURE,
            r"water(?:lek|melder|sensor|detector)|lekkage|water\s+leak|leak\s+(?:detector|sensor)",
        ),
        (BinarySensorDeviceClass.GAS, r"gas(?:melder|sensor|detector)|gas\s+(?:detector|alarm|sensor|leak)"),
        (BinarySensorDeviceClass.GLASS_BREAK, r"glasbreuk(?:melder|sensor|detector)?|glass\s*break"),
        (BinarySensorDeviceClass.VIBRATION, r"tril(?:melder|sensor|detector)|vibration"),
        (BinarySensorDeviceClass.TAMPER, r"sab|sabotage|tamper"),
    )
)


def zone_device_class(zone_type: int | None, name: str) -> BinarySensorDeviceClass | None:
    """Use a specific panel role, or a clear detector name for generic inputs."""
    if zone_type != 4 and zone_type not in _NAME_BASED_TYPES:
        return _ROLE_CLASSES.get(zone_type)

    classes = {device_class for device_class, pattern in _DETECTOR_NAMES if pattern.search(name)}
    if zone_type == 4:  # Fire
        fire_classes = classes & {
            BinarySensorDeviceClass.HEAT,
            BinarySensorDeviceClass.SAFETY,
            BinarySensorDeviceClass.SMOKE,
        }
        if len(fire_classes) > 1:
            return BinarySensorDeviceClass.SAFETY
        return next(iter(fire_classes), BinarySensorDeviceClass.SMOKE)

    if BinarySensorDeviceClass.GARAGE_DOOR in classes:
        classes.discard(BinarySensorDeviceClass.DOOR)
    if not classes and _FIRE_NAME.search(name):
        return BinarySensorDeviceClass.SMOKE
    return next(iter(classes)) if len(classes) == 1 else None
