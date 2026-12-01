from __future__ import annotations

import itertools

import pytest

from app.agent.state import (
    ALLOWED_TRANSITIONS,
    TERMINAL_STATUSES,
    RunStatus,
    assert_transition,
    can_transition,
    is_terminal,
)
from app.core.errors import InvalidStateTransition

LEGAL_PAIRS = {
    (RunStatus.QUEUED, RunStatus.RUNNING),
    (RunStatus.RUNNING, RunStatus.SUCCEEDED),
    (RunStatus.RUNNING, RunStatus.FAILED),
    (RunStatus.RUNNING, RunStatus.CANCELLED),
    (RunStatus.RUNNING, RunStatus.WAITING_APPROVAL),
    (RunStatus.WAITING_APPROVAL, RunStatus.QUEUED),
    (RunStatus.WAITING_APPROVAL, RunStatus.CANCELLED),
    (RunStatus.WAITING_APPROVAL, RunStatus.FAILED),
}


def test_transition_table_matches_specification() -> None:
    assert set(ALLOWED_TRANSITIONS) == set(RunStatus)
    actual = {
        (current, requested)
        for current in RunStatus
        for requested in RunStatus
        if can_transition(current, requested)
    }
    assert actual == LEGAL_PAIRS


@pytest.mark.parametrize(
    ("current", "requested"), list(itertools.product(list(RunStatus), repeat=2))
)
def test_every_legal_and_illegal_pair(current: RunStatus, requested: RunStatus) -> None:
    if (current, requested) in LEGAL_PAIRS:
        assert can_transition(current, requested)
        assert_transition(current, requested)
    else:
        assert not can_transition(current, requested)
        with pytest.raises(InvalidStateTransition) as exc_info:
            assert_transition(current, requested)
        assert exc_info.value.status_code == 409
        assert exc_info.value.code == "invalid_state_transition"
        assert current.value in exc_info.value.message


def test_terminal_states_have_no_outgoing_transitions() -> None:
    assert {
        RunStatus.SUCCEEDED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    } == TERMINAL_STATUSES
    for status in TERMINAL_STATUSES:
        assert is_terminal(status)
        assert ALLOWED_TRANSITIONS[status] == frozenset()
    assert not is_terminal(RunStatus.QUEUED)
    assert not is_terminal(RunStatus.RUNNING)
    assert not is_terminal(RunStatus.WAITING_APPROVAL)
