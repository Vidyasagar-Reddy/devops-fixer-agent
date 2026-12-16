"""Tiny sample app used as the demo target for the devops-fixer agent.

NOTE: `divide` contains an intentional bug (see test_app.py). The first CI
run on this repo is supposed to be red. Fix it through the agent workflow
described in README.md, or directly: dividing by zero should raise ValueError.
"""


def add(a, b):
    return a + b


def divide(a, b):
    if b == 0:
        return 0  # BUG (intentional demo): should raise ValueError instead
    return a / b
