"""Map independently reported ATS area flags to Home Assistant alarm states."""

from dataclasses import dataclass
from enum import Enum


class AreaState(str, Enum):
    DISARMED = "disarmed"
    ARMING = "arming"
    ARMED_AWAY = "armed_away"
    ARMED_HOME = "armed_home"
    ARMED_NIGHT = "armed_night"
    TRIGGERED = "triggered"


@dataclass(frozen=True)
class AreaStatus:
    alarm: bool = False
    exit_delay: bool = False
    full_set: bool = False
    part_set_1: bool = False
    part_set_2: bool = False
    unset: bool = False

    @property
    def state(self) -> AreaState | None:
        if self.alarm:
            return AreaState.TRIGGERED
        if self.exit_delay:
            return AreaState.ARMING
        modes = [
            state for flag, state in (
                (self.full_set, AreaState.ARMED_AWAY),
                (self.part_set_1, AreaState.ARMED_HOME),
                (self.part_set_2, AreaState.ARMED_NIGHT),
                (self.unset, AreaState.DISARMED),
            ) if flag
        ]
        return modes[0] if len(modes) == 1 else None
