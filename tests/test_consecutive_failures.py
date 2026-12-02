import pytest

from src.utils.worker import ConsecutiveFailures, PersistentFailure


def test_limit_below_one_is_rejected():
    with pytest.raises(ValueError, match="limit must be >= 1"):
        ConsecutiveFailures(limit=0)


def test_below_limit_failures():
    counter = ConsecutiveFailures(limit=3)
    for _ in range(2):
        counter.failure(RuntimeError("Serial timeout"))
    assert counter.count == 2


def test_raises_exactly_at_limit():
    counter = ConsecutiveFailures(limit=3)

    counter.failure(RuntimeError("Serial timeout"))
    counter.failure(RuntimeError("Serial timeout"))

    with pytest.raises(PersistentFailure):
        counter.failure(RuntimeError("Serial timeout"))


def test_count_reset():
    counter = ConsecutiveFailures(limit=5)

    for _ in range(2):
        counter.failure(RuntimeError("Serial timeout"))
    assert counter.count == 2

    counter.success()
    assert counter.count == 0

    for _ in range(3):
        counter.failure(RuntimeError("Serial timeout"))
    assert counter.count == 3


def test_error_cause():
    counter = ConsecutiveFailures(limit=1)
    original = RuntimeError("serial timeout")

    with pytest.raises(PersistentFailure) as exc_info:
        counter.failure(original)

    assert exc_info.value.__cause__ is original
