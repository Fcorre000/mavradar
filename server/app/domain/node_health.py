"""Which heartbeat readings need the maintainer's attention (UC2 step 4, UC12). Pure, no I/O."""

from enum import StrEnum

from app.config import HealthLimits
from app.contract import HeartbeatIn, NodeStatus


class HealthFlag(StrEnum):
    """Stored in nodes/{nodeId} flags. A node can be online and still carry flags."""

    BATTERY_LOW = "batteryLow"
    BATTERY_HIGH = "batteryHigh"
    TEMP_LOW = "tempLow"
    TEMP_HIGH = "tempHigh"
    FAULTED = "faulted"  # the node says its detector isn't working


def health_flags(heartbeat: HeartbeatIn, limits: HealthLimits) -> tuple[HealthFlag, ...]:
    """Out-of-range readings, in a fixed order so an unchanged set compares equal."""
    flags: list[HealthFlag] = []
    if heartbeat.battery_voltage < limits.battery_low_v:
        flags.append(HealthFlag.BATTERY_LOW)
    if heartbeat.battery_voltage > limits.battery_high_v:
        flags.append(HealthFlag.BATTERY_HIGH)
    if heartbeat.enclosure_temp_c < limits.temp_low_c:
        flags.append(HealthFlag.TEMP_LOW)
    if heartbeat.enclosure_temp_c > limits.temp_high_c:
        flags.append(HealthFlag.TEMP_HIGH)
    if heartbeat.status is NodeStatus.FAULTED:
        flags.append(HealthFlag.FAULTED)
    return tuple(flags)
