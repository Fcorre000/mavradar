"""AlertPolicy: which followers get an alert, and on which channel (SD2 messages 15 to 18)."""

from collections.abc import Sequence
from dataclasses import dataclass

from app.contract import AlertMode
from app.domain.crossing_state import AlertKind
from app.services.alert_rules import (
    AlertContext,
    AlertModeRule,
    AlertRule,
    AlertTypeRule,
    CommuteWindowRule,
    LatenessRule,
    LogOnlyRule,
    MinimumBlockageRule,
    MutedRule,
    QuietHoursRule,
    ToldAlreadyRule,
)
from app.services.notifications import Channel
from app.services.subscriptions import SubscriptionMap

# Rules that are the same for every device come first, so a crossing in logOnly checks nothing else.
HOT_PATH_RULES: tuple[AlertRule, ...] = (
    AlertModeRule(),
    LogOnlyRule(),
    LatenessRule(),
    AlertTypeRule(),
    MutedRule(),
    QuietHoursRule(),
    CommuteWindowRule(),
    MinimumBlockageRule(),
    ToldAlreadyRule(),
)


@dataclass(frozen=True)
class Recipients:
    tokens: list[str]
    channel: Channel


class AlertPolicy:
    def __init__(self, subscriptions: SubscriptionMap, rules: Sequence[AlertRule] = HOT_PATH_RULES) -> None:
        self._subscriptions = subscriptions
        self._rules = rules

    def recipients(self, ctx: AlertContext) -> Recipients:
        if ctx.kind is AlertKind.BLOCKED and ctx.minimum is None:
            # Blocked waits for each device's minimum blockage time, so it goes out from the
            # 1, 3 and 5 minute checks (SD4), never from the event itself.
            return Recipients([], Channel.TRAIN_ALERTS)
        tokens = [
            device.token
            for device in self._subscriptions.followers(ctx.crossing_id)
            if all(rule.allows(device, ctx) for rule in self._rules)
        ]
        return Recipients(tokens, Channel.TRAIN_ALERTS)

    def status_note_recipients(self, crossing_id: str, alert_mode: AlertMode) -> Recipients:
        """Who hears "status unknown" (SD6): every follower, whatever their alert types, mute,
        quiet hours or commute windows, as the app's shouldDeliver has it. A logOnly crossing alerts
        nobody about anything. Always service-status."""
        if alert_mode is AlertMode.LOG_ONLY:
            return Recipients([], Channel.SERVICE_STATUS)
        followers = self._subscriptions.followers(crossing_id)
        return Recipients([device.token for device in followers], Channel.SERVICE_STATUS)
