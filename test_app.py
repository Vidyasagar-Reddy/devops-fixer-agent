"""Sample tests. `test_divide_by_zero_raises` fails against the current
app.py on purpose — that red CI run is the agent's first job."""

import pytest

from app import add, divide


def test_add():
    assert add(2, 3) == 5


def test_divide():
    assert divide(10, 2) == 5


def test_divide_by_zero_raises():
    with pytest.raises(ValueError):
        divide(1, 0)
