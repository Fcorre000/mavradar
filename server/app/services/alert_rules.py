"""The alert rules: one small class per condition, each saying whether one device may get one alert
(07, Strategy card). AlertPolicy runs them in order; a device needs a yes from every rule.

Blocked alerts go out only from the 1, 3 and 5 minute checks (SD4), which set `minimum`.
"""

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Protocol, assert_never
from zoneinfo import ZoneInfo

from app.contract import APPROACHING_MAX_AGE_S, CLEARED_MAX_AGE_S, AlertMode, CommuteWindowDoc
from app.domain.crossing_state import AlertKind
from app.repositories.base import ToldRecord
from app.services.subscriptions import Device

# For a device that hasn't written its timeZone yet (task A3). Every crossing so far is in Arlington.
DEFAULT_TIME_ZONE = "America/Chicago"


@dataclass(frozen=True)
class AlertContext:
    """Everything about one alert that the rules need, the same for every device."""

    crossing_id: str
    kind: AlertKind
    log_only: bool
    alert_mode: AlertMode
    age: timedelta  # how old the event is
    now: datetime  # when the phone would buzz; the time rules use this, not the event time
    told: ToldRecord
    minimum: int | None = None  # minutes the blockage has lasted, set by a blockage check only


class AlertRule(Protocol):
    def allows(self, device: Device, ctx: AlertContext) -> bool: ...


def in_window(t: time, start: time, end: time) -> bool:
    """Whether a time of day falls in [start, end). A window whose start is later than its end
    wraps past midnight, so it is two pieces: from start to midnight, and from midnight to end."""
    if start <= end:
        return start <= t < end
    return t >= start or t < end


def local_now(device: Device, ctx: AlertContext) -> datetime:
    try:
        zone = ZoneInfo(device.doc.time_zone or DEFAULT_TIME_ZONE)
    except (KeyError, ValueError, OSError):
        # A name this server doesn't know (not found is a KeyError). Any app user can write one, and
        # raising here would stop the alert for every follower.
        zone = ZoneInfo(DEFAULT_TIME_ZONE)
    return ctx.now.astimezone(zone)


class AlertModeRule:
    """The crossing's alert mode (D1, OQ19). A crossing that isn't configured is logOnly."""

    def allows(self, device: Device, ctx: AlertContext) -> bool:
        match ctx.alert_mode:
            case AlertMode.LOG_ONLY:
                return False
            case AlertMode.BLOCKED_AND_CLEARED:
                return ctx.kind is not AlertKind.APPROACHING
            case AlertMode.ALL:
                return True
            case _:
                assert_never(ctx.alert_mode)


class LogOnlyRule:
    """An event the node flagged log-only still updates the state and history, but alerts nobody."""

    def allows(self, device: Device, ctx: AlertContext) -> bool:
        return not ctx.log_only


class LatenessRule:
    """Drops an alert that is too old to help (OQ17). Only these two kinds have limits in the contract."""

    def allows(self, device: Device, ctx: AlertContext) -> bool:
        match ctx.kind:
            case AlertKind.APPROACHING:
                return ctx.age <= timedelta(seconds=APPROACHING_MAX_AGE_S)
            case AlertKind.CLEARED:
                return ctx.age <= timedelta(seconds=CLEARED_MAX_AGE_S)
            case AlertKind.BLOCKED | AlertKind.STOPPED:
                return True
            case _:
                assert_never(ctx.kind)


class AlertTypeRule:
    """The alert types the person switched on. Before the app writes them (A3), the app's own
    defaults apply: blocked, stopped and cleared on, approaching off."""

    def allows(self, device: Device, ctx: AlertContext) -> bool:
        types = device.doc.alert_types
        match ctx.kind:
            case AlertKind.APPROACHING:
                return types.approaching if types else False
            case AlertKind.BLOCKED:
                return types.blocked if types else True
            case AlertKind.STOPPED:
                return types.stopped if types else True
            case AlertKind.CLEARED:
                return types.cleared if types else True
            case _:
                assert_never(ctx.kind)


class MutedRule:
    """Mute today (OQ22): no train alerts until the end of the phone's local day, as the app saved it."""

    def allows(self, device: Device, ctx: AlertContext) -> bool:
        until = device.doc.muted_until
        return until is None or ctx.now >= until


class QuietHoursRule:
    """No alerts inside quiet hours. They are dropped, not held: hours later they would be stale."""

    def allows(self, device: Device, ctx: AlertContext) -> bool:
        quiet = device.doc.quiet_hours
        if quiet is None:
            return True
        t = local_now(device, ctx).time()
        return not in_window(t, time.fromisoformat(quiet.start), time.fromisoformat(quiet.end))


class CommuteWindowRule:
    """With commute windows set, alerts only come inside one of them ("alerts only come when you
    drive"). None or an empty list means no windows, so no limit."""

    def allows(self, device: Device, ctx: AlertContext) -> bool:
        windows = device.doc.commute_windows
        if not windows:
            return True
        local = local_now(device, ctx)
        return any(_in_commute(window, local) for window in windows)


def _in_commute(window: CommuteWindowDoc, local: datetime) -> bool:
    """A window's days are the days it starts on: Mon 22:00 to 02:00 runs into early Tuesday."""
    t, start, end = local.time(), time.fromisoformat(window.start), time.fromisoformat(window.end)
    if start <= end:
        return local.isoweekday() in window.days and start <= t < end
    if t >= start:
        return local.isoweekday() in window.days
    if t < end:
        return (local - timedelta(days=1)).isoweekday() in window.days
    return False


# What a device without minBlockMin gets: the app's own default (prefs.ts).
DEFAULT_MIN_BLOCK_MIN = 1


class MinimumBlockageRule:
    """Blocked goes to a device once the blockage has lasted its minimum blockage time (OQ9). At
    most, not exactly: if the 1-minute check never ran, the 3-minute one still reaches a
    1-minute device. ToldAlreadyRule keeps it to once."""

    def allows(self, device: Device, ctx: AlertContext) -> bool:
        match ctx.kind:
            case AlertKind.BLOCKED:
                wants = device.doc.min_block_min or DEFAULT_MIN_BLOCK_MIN
                return ctx.minimum is not None and wants <= ctx.minimum
            case AlertKind.APPROACHING | AlertKind.STOPPED | AlertKind.CLEARED:
                return True
            case _:
                assert_never(ctx.kind)


class ToldAlreadyRule:
    """Blocked goes once per blockage; stopped only to phones told blocked; cleared only to phones
    told blocked or stopped. The memory is wiped when the train clears, so it covers the current
    blockage only."""

    def allows(self, device: Device, ctx: AlertContext) -> bool:
        told = ctx.told.get(device.token, frozenset())
        match ctx.kind:
            case AlertKind.BLOCKED:
                return AlertKind.BLOCKED not in told
            case AlertKind.STOPPED:
                return AlertKind.BLOCKED in told and AlertKind.STOPPED not in told
            case AlertKind.CLEARED:
                return AlertKind.BLOCKED in told or AlertKind.STOPPED in told
            case AlertKind.APPROACHING:
                return True
            case _:
                assert_never(ctx.kind)
