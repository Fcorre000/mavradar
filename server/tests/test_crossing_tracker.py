"""CrossingTracker: trusts the node, ignores events older than the current state, reports age."""

import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.contract import CrossingEventIn, ReportedState
from app.domain.crossing_state import AlertKind
from app.services.crossing_tracker import CrossingReading, CrossingTracker, FinishedBlockage

S = ReportedState
CROSSING = "794980D"
T0 = datetime(2026, 11, 3, 14, 0, tzinfo=UTC)


def event(from_state: ReportedState, to_state: ReportedState, at: datetime) -> CrossingEventIn:
    return CrossingEventIn(
        schema_version=1,
        event_id=uuid4(),
        node_id="node-a",
        crossing_id=CROSSING,
        from_state=from_state,
        to_state=to_state,
        occurred_at=at,
        log_only=False,
    )


def test_unknown_crossing_starts_offline_and_takes_any_legal_event() -> None:
    tracker = CrossingTracker()
    assert tracker.state(CROSSING) is S.SENSOR_OFFLINE

    outcome = tracker.apply(event(S.BLOCKED, S.CLEAR, T0), received_at=T0)

    assert outcome.applied
    assert tracker.state(CROSSING) is S.CLEAR


def test_alert_comes_from_the_events_own_change() -> None:
    # After a restart the server believes offline, but the node says blocked to clear: the people
    # told "blocked" before the restart still need their cleared alert.
    tracker = CrossingTracker()

    assert tracker.apply(event(S.BLOCKED, S.CLEAR, T0), received_at=T0).alert is AlertKind.CLEARED


def test_mismatch_trusts_the_node_and_warns(caplog: pytest.LogCaptureFixture) -> None:
    tracker = CrossingTracker()
    tracker.apply(event(S.APPROACHING, S.CLEAR, T0), received_at=T0)  # server now believes clear

    with caplog.at_level(logging.WARNING):
        outcome = tracker.apply(event(S.BLOCKED, S.CLEAR, T0 + timedelta(minutes=5)), received_at=T0)

    assert outcome.applied
    assert outcome.alert is AlertKind.CLEARED
    assert tracker.state(CROSSING) is S.CLEAR
    assert "missed an event" in caplog.text


def test_no_warning_when_the_story_matches(caplog: pytest.LogCaptureFixture) -> None:
    tracker = CrossingTracker()
    tracker.apply(event(S.CLEAR, S.APPROACHING, T0), received_at=T0)

    with caplog.at_level(logging.WARNING):
        tracker.apply(event(S.APPROACHING, S.BLOCKED, T0 + timedelta(seconds=5)), received_at=T0)

    assert caplog.text == ""


def test_older_event_goes_to_history_only() -> None:
    tracker = CrossingTracker()
    tracker.apply(event(S.BLOCKED, S.CLEAR, T0 + timedelta(minutes=5)), received_at=T0)

    outcome = tracker.apply(event(S.CLEAR, S.BLOCKED, T0), received_at=T0)

    assert not outcome.applied
    assert outcome.alert is None
    assert tracker.state(CROSSING) is S.CLEAR


def test_same_time_is_not_older() -> None:
    tracker = CrossingTracker()
    tracker.apply(event(S.CLEAR, S.APPROACHING, T0), received_at=T0)

    outcome = tracker.apply(event(S.APPROACHING, S.BLOCKED, T0), received_at=T0)

    assert outcome.applied
    assert tracker.state(CROSSING) is S.BLOCKED


def test_age_is_receive_time_minus_occurred_at() -> None:
    tracker = CrossingTracker()

    outcome = tracker.apply(event(S.CLEAR, S.APPROACHING, T0), received_at=T0 + timedelta(seconds=90))

    assert outcome.age == timedelta(seconds=90)


def test_crossings_are_tracked_separately() -> None:
    tracker = CrossingTracker()
    other = event(S.CLEAR, S.BLOCKED, T0).model_copy(update={"crossing_id": "123456A"})

    tracker.apply(other, received_at=T0)

    assert tracker.state("123456A") is S.BLOCKED
    assert tracker.state(CROSSING) is S.SENSOR_OFFLINE


# The crossing's times (what the crossing document shows)


def at_minute(m: int) -> datetime:
    return T0 + timedelta(minutes=m)


def run(*changes: tuple[ReportedState, ReportedState, int]) -> CrossingReading:
    """Applies changes as (from, to, minute) and returns the crossing's reading."""
    tracker = CrossingTracker()
    for from_state, to_state, minute in changes:
        tracker.apply(event(from_state, to_state, at_minute(minute)), received_at=at_minute(minute))
    reading = tracker.reading(CROSSING)
    assert reading is not None
    return reading


def test_no_reading_before_any_event() -> None:
    assert CrossingTracker().reading(CROSSING) is None


def test_a_train_that_starts_moving_again_is_still_the_same_blockage() -> None:
    # 2:00 blocked, 2:05 stopped, 2:12 moving again: blocked since 2:00, no longer stopped.
    reading = run((S.CLEAR, S.BLOCKED, 0), (S.BLOCKED, S.STOPPED, 5), (S.STOPPED, S.BLOCKED, 12))

    # Still the 2:00 blockage, no longer stopped, but it did stop (for the History record).
    assert reading == CrossingReading(S.BLOCKED, since=at_minute(0), had_stop=True)


def test_stopping_keeps_the_start_and_sets_stopped_at() -> None:
    reading = run((S.CLEAR, S.BLOCKED, 0), (S.BLOCKED, S.STOPPED, 5))

    assert (reading.since, reading.stopped_at) == (at_minute(0), at_minute(5))


def test_approaching_then_blocked_keeps_when_it_was_seen() -> None:
    reading = run((S.CLEAR, S.APPROACHING, 0), (S.APPROACHING, S.BLOCKED, 1))

    assert (reading.detected_at, reading.since) == (at_minute(0), at_minute(1))


def test_clearing_ends_the_blockage() -> None:
    reading = run((S.CLEAR, S.APPROACHING, 0), (S.APPROACHING, S.BLOCKED, 1), (S.BLOCKED, S.CLEAR, 9))

    assert reading == CrossingReading(S.CLEAR, clear_since=at_minute(9))


def test_approaching_keeps_when_it_last_cleared() -> None:
    reading = run((S.BLOCKED, S.CLEAR, 0), (S.CLEAR, S.APPROACHING, 30))

    assert (reading.clear_since, reading.detected_at) == (at_minute(0), at_minute(30))


def test_an_outage_keeps_the_blockage() -> None:
    reading = run(
        (S.CLEAR, S.BLOCKED, 0),
        (S.BLOCKED, S.STOPPED, 5),
        (S.STOPPED, S.SENSOR_OFFLINE, 6),
        (S.SENSOR_OFFLINE, S.STOPPED, 20),
    )

    assert reading == CrossingReading(S.STOPPED, since=at_minute(0), stopped_at=at_minute(5), had_stop=True)


def test_a_new_blockage_starts_its_own_clock() -> None:
    reading = run((S.CLEAR, S.BLOCKED, 0), (S.BLOCKED, S.CLEAR, 9), (S.CLEAR, S.BLOCKED, 40))

    assert reading.since == at_minute(40)


def test_after_a_restart_the_events_change_sets_the_times() -> None:
    # The server remembers nothing, so the blockage seems to start when it first hears of it.
    assert run((S.BLOCKED, S.STOPPED, 7)) == CrossingReading(
        S.STOPPED, since=at_minute(7), stopped_at=at_minute(7), had_stop=True
    )


# The finished blockage, for History


def finish(*changes: tuple[ReportedState, ReportedState, int]) -> FinishedBlockage | None:
    tracker = CrossingTracker()
    outcome = None
    for from_state, to_state, minute in changes:
        outcome = tracker.apply(event(from_state, to_state, at_minute(minute)), received_at=at_minute(minute))
    assert outcome is not None
    return outcome.finished


def test_a_train_that_stopped_then_moved_on_is_recorded_as_stopped() -> None:
    # 2:00 blocked, 2:05 stopped, 2:12 moving again, 2:20 clear.
    finished = finish(
        (S.CLEAR, S.BLOCKED, 0),
        (S.BLOCKED, S.STOPPED, 5),
        (S.STOPPED, S.BLOCKED, 12),
        (S.BLOCKED, S.CLEAR, 20),
    )

    assert finished == FinishedBlockage(start=at_minute(0), end=at_minute(20), stopped=True)


def test_a_train_that_never_stopped() -> None:
    assert finish((S.CLEAR, S.BLOCKED, 0), (S.BLOCKED, S.CLEAR, 4)) == FinishedBlockage(
        start=at_minute(0), end=at_minute(4), stopped=False
    )


def test_the_next_blockage_starts_unticked() -> None:
    finished = finish(
        (S.CLEAR, S.BLOCKED, 0),
        (S.BLOCKED, S.STOPPED, 2),
        (S.STOPPED, S.CLEAR, 9),
        (S.CLEAR, S.BLOCKED, 30),
        (S.BLOCKED, S.CLEAR, 35),
    )

    assert finished is not None and not finished.stopped


def test_no_blockage_no_record(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert finish((S.CLEAR, S.APPROACHING, 0), (S.APPROACHING, S.CLEAR, 1)) is None

    assert caplog.text == ""  # not a blockage with a lost start, just a train that never arrived


def test_an_unknown_start_is_not_recorded() -> None:
    assert finish((S.BLOCKED, S.CLEAR, 3)) is None  # the server restarted mid-blockage


def test_a_start_only_a_heartbeat_gave_is_not_recorded_when_the_clear_began_before_it() -> None:
    # The node dates a clear when the train left, and says blocked until it is sure. A server that
    # restarted in between knows no other start, and a negative length would never save.
    tracker = CrossingTracker()
    tracker.reconcile(CROSSING, S.BLOCKED, at_minute(5))

    outcome = tracker.apply(event(S.BLOCKED, S.CLEAR, at_minute(4)), received_at=at_minute(6))

    assert outcome.applied and outcome.finished is None


# reconcile: a heartbeat's state (SD5)


def test_reconcile_after_a_restart_sets_the_state() -> None:
    tracker = CrossingTracker()

    outcome = tracker.reconcile(CROSSING, S.BLOCKED, T0)

    assert outcome is not None and outcome.restored
    assert tracker.reading(CROSSING) == CrossingReading(S.BLOCKED, since=T0)


def test_reconcile_after_a_restart_records_even_an_offline_node() -> None:
    tracker = CrossingTracker()

    assert tracker.reconcile(CROSSING, S.SENSOR_OFFLINE, T0) is not None
    assert tracker.reading(CROSSING) == CrossingReading(S.SENSOR_OFFLINE)


def test_reconcile_with_the_same_state_changes_nothing() -> None:
    tracker = CrossingTracker()
    tracker.apply(event(S.CLEAR, S.BLOCKED, T0), received_at=T0)

    assert tracker.reconcile(CROSSING, S.BLOCKED, T0 + timedelta(seconds=30)) is None


def test_reconcile_ignores_a_heartbeat_built_before_the_last_event() -> None:
    tracker = CrossingTracker()
    tracker.apply(event(S.CLEAR, S.BLOCKED, T0), received_at=T0)

    assert tracker.reconcile(CROSSING, S.CLEAR, T0 - timedelta(seconds=1)) is None
    assert tracker.state(CROSSING) is S.BLOCKED


def test_an_event_older_than_a_heartbeat_still_applies() -> None:
    """The heartbeat overtook it: only events decide which event is out of order."""
    tracker = CrossingTracker()
    tracker.apply(event(S.APPROACHING, S.CLEAR, T0), received_at=T0)
    tracker.reconcile(CROSSING, S.BLOCKED, T0 + timedelta(seconds=60))

    late = event(S.CLEAR, S.BLOCKED, T0 + timedelta(seconds=30))
    outcome = tracker.apply(late, received_at=T0 + timedelta(seconds=70))

    assert outcome.applied and outcome.alert is AlertKind.BLOCKED
    assert tracker.reading(CROSSING) == CrossingReading(
        S.BLOCKED, since=T0 + timedelta(seconds=30), clear_since=T0
    )


def test_reconcile_leaves_ending_a_blockage_to_the_event_still_waiting() -> None:
    tracker = CrossingTracker()
    tracker.apply(event(S.CLEAR, S.BLOCKED, T0), received_at=T0)

    assert tracker.reconcile(CROSSING, S.CLEAR, T0 + timedelta(minutes=3), events_waiting=True) is None
    assert tracker.state(CROSSING) is S.BLOCKED


def test_reconcile_back_from_offline_continues_the_blockage() -> None:
    tracker = CrossingTracker()
    tracker.apply(event(S.CLEAR, S.BLOCKED, T0), received_at=T0)
    tracker.apply(event(S.BLOCKED, S.SENSOR_OFFLINE, T0 + timedelta(minutes=1)), received_at=T0)

    outcome = tracker.reconcile(CROSSING, S.STOPPED, T0 + timedelta(minutes=4))

    assert outcome is not None and outcome.restored and not outcome.ended_blockage
    reading = tracker.reading(CROSSING)
    assert reading is not None and reading.since == T0 and reading.had_stop


def test_reconcile_mismatch_is_not_a_restore() -> None:
    tracker = CrossingTracker()
    tracker.apply(event(S.APPROACHING, S.CLEAR, T0), received_at=T0)

    outcome = tracker.reconcile(CROSSING, S.BLOCKED, T0 + timedelta(seconds=30))

    assert outcome is not None and not outcome.restored and not outcome.ended_blockage
    assert outcome.before is S.CLEAR and outcome.after is S.BLOCKED


@pytest.mark.parametrize("after", [S.CLEAR, S.APPROACHING])
def test_reconcile_away_from_a_blockage_ends_it(after: ReportedState) -> None:
    tracker = CrossingTracker()
    tracker.apply(event(S.CLEAR, S.BLOCKED, T0), received_at=T0)

    outcome = tracker.reconcile(CROSSING, after, T0 + timedelta(minutes=3))

    assert outcome is not None and outcome.ended_blockage


def test_reconcile_from_offline_mid_blockage_to_clear_ends_it() -> None:
    tracker = CrossingTracker()
    tracker.apply(event(S.CLEAR, S.BLOCKED, T0), received_at=T0)
    tracker.apply(event(S.BLOCKED, S.SENSOR_OFFLINE, T0 + timedelta(minutes=1)), received_at=T0)

    outcome = tracker.reconcile(CROSSING, S.CLEAR, T0 + timedelta(minutes=4))

    assert outcome is not None and outcome.restored and outcome.ended_blockage


def test_reconcile_to_offline_keeps_the_blockage_open() -> None:
    tracker = CrossingTracker()
    tracker.apply(event(S.CLEAR, S.BLOCKED, T0), received_at=T0)

    outcome = tracker.reconcile(CROSSING, S.SENSOR_OFFLINE, T0 + timedelta(minutes=1))

    assert outcome is not None and not outcome.ended_blockage
    reading = tracker.reading(CROSSING)
    assert reading is not None and reading.since == T0
