"""Bounded event-sequence tests of the in-process fixture."""
import random
import time

from fixture import EVENTS, transition


def terminal_regression(events, step):
    state = "queued"
    for event in events:
        previous, state = state, step(state, event)
        if previous == "stopped" and state != previous:
            return True
    return False


def legacy(state, event):
    # Explicit fault injection reproducing the versioned synthetic defect.
    return "running" if event == "start" else transition(state, event)


def reduce_events(events, step):
    kept = list(events)
    for index in reversed(range(len(events))):
        trial = kept[:index] + kept[index + 1:]
        if terminal_regression(trial, step):
            kept = trial
    return kept


def run_monkey(seed, limit=128, seconds=2, stop=None, demo=False):
    if not 1 <= limit <= 256 or not 0 < seconds <= 5:
        raise ValueError("Limit must be 1–256 events and duration (0, 5] seconds")
    rng = random.Random(seed)
    step = legacy if demo else transition
    deadline = time.monotonic() + seconds
    events = []
    state = "queued"
    for _ in range(limit):
        if stop and stop.exists():
            return dict(status="stopped", delivered=len(events), seed=seed)
        if time.monotonic() >= deadline:
            return dict(status="timeout", delivered=len(events), seed=seed)
        event = rng.choice(EVENTS)
        events.append(event)
        previous, state = state, step(state, event)
        if previous == "stopped" and state != previous:
            minimal = reduce_events(events, step)
            if not terminal_regression(minimal, step):
                raise RuntimeError("Finding could not be reproduced")
            return dict(status="finding", delivered=len(events), seed=seed, sequence=events,
                        minimized=minimal, observed=state, expected=previous,
                        fixture="legacy" if demo else "current", code="terminal-job-restarted")
    return dict(status="passed", delivered=len(events), seed=seed, fixture="current" if not demo else "legacy")
