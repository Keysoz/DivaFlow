"""Store link state machine (TASK-PUB-02, DEC-06)."""

from rules_engine import CLOSE_AFTER_SUCCESSES, OPEN_AFTER_FAILURES, next_link_state


def test_three_failures_open_the_circuit() -> None:
    state, failures, successes = "unknown", 0, 0
    for expected_failures in (1, 2, OPEN_AFTER_FAILURES):
        transition = next_link_state(state, failures, successes, healthy=False)
        state, failures, successes = (
            transition.state,
            transition.consecutive_failures,
            transition.consecutive_successes,
        )
        assert failures == expected_failures
    assert state == "store_offline"


def test_two_failures_do_not_open() -> None:
    transition = next_link_state("store_online", 1, 0, healthy=False)
    assert transition.state == "store_online"
    assert transition.consecutive_failures == 2
    assert transition.changed is False


def test_three_successes_close_the_circuit() -> None:
    state, failures, successes = "store_offline", OPEN_AFTER_FAILURES, 0
    for _ in range(CLOSE_AFTER_SUCCESSES):
        transition = next_link_state(state, failures, successes, healthy=True)
        state, failures, successes = (
            transition.state,
            transition.consecutive_failures,
            transition.consecutive_successes,
        )
    assert state == "store_online"
    assert failures == 0
    assert successes == CLOSE_AFTER_SUCCESSES


def test_a_failure_resets_the_success_streak() -> None:
    transition = next_link_state("store_offline", 0, 2, healthy=False)
    assert transition.consecutive_successes == 0
    assert transition.consecutive_failures == 1


def test_online_requires_three_successes_from_unknown() -> None:
    transition = next_link_state("unknown", 0, 0, healthy=True)
    assert transition.state == "unknown"
    assert transition.changed is False
    transition = next_link_state("unknown", 0, 2, healthy=True)
    assert transition.state == "store_online"
    assert transition.changed is True
