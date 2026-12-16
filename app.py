"""Tiny sample app used as the demo target for the devops-fixer agent.

The divide function raises ValueError when its divisor is zero.
"""


def add(a, b):
    return a + b


def divide(a, b):
    if b == 0:
        raise ValueError("Cannot divide by zero")
    return a / b
