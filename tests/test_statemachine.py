# LLM generated tests
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from klipper_auto_image.statemachine import WS_GRACE_SECONDS, PrinterStateMachine
from klipper_auto_image.utils import (
    EndSession,
    KlippyState,
    KlippyStateUpdate,
    MoonrakerConnected,
    StartCapture,
    StartSession,
    State,
    StopCapture,
    SubscriptionResponse,
    SubscriptionUpdate,
    Tick,
)

POST_PRINTING_TIME = 60
T0 = datetime(2026, 1, 1, tzinfo=ZoneInfo("Europe/Oslo"))


def at(seconds):
    return T0 + timedelta(seconds=seconds)


# Message builders. `t` is seconds after T0.


def snapshot(t, state, layer=None, filename="a.gcode", total_duration=10.0):
    print_stats = {
        "state": state,
        "filename": filename,
        "info": {"current_layer": layer, "total_layer": 9},
        "total_duration": total_duration,
        "print_duration": total_duration / 2,
    }
    return SubscriptionResponse(
        moonraker_time=t,
        objects_status={"print_stats": print_stats},
        registered_time=at(t),
    )


def update(t, **print_stats):
    return SubscriptionUpdate(
        moonraker_time=t,
        objects_changed={"print_stats": print_stats},
        registered_time=at(t),
    )


def layer(t, n):
    return update(t, info={"current_layer": n})


def klippy(t, state):
    return KlippyStateUpdate(klippy_state=state, registered_time=at(t))


def tick(t):
    return Tick(registered_time=at(t))


def moonraker(t, connected):
    return MoonrakerConnected(connection_up=connected, registered_time=at(t))


@pytest.fixture
def sm():
    return PrinterStateMachine(post_printing_time=POST_PRINTING_TIME)


def names(actions):
    return [type(a).__name__ for a in actions]


# Each scenario is a list of (message, expected action names, expected state)
# applied in order to a fresh state machine.
SCENARIOS = {
    "first contact, idle printer": [
        (snapshot(0, "standby"), [], State.IDLE),
        (tick(1), [], State.IDLE),
    ],
    "first contact, already printing": [
        (snapshot(0, "printing", layer=5), ["StartSession"], State.PRINTING),
        (tick(1), ["StartCapture"], State.PRINTING),
    ],
    "first contact, paused": [
        (snapshot(0, "paused", layer=5), ["StartSession"], State.PAUSED),
    ],
    "tick before any snapshot": [
        (tick(0), [], State.UNKNOWN),
    ],
    "full print with pause": [
        (snapshot(0, "standby"), [], State.IDLE),
        (update(1, state="printing"), ["StartSession"], State.PRINTING),
        (layer(2, 1), ["StartCapture"], State.PRINTING),
        (layer(3, 2), [], State.PRINTING),
        (update(4, state="paused"), [], State.PAUSED),
        (update(5, state="printing"), [], State.PRINTING),
        (update(6, state="complete"), [], State.POST_PRINTING),
        (tick(6 + POST_PRINTING_TIME - 1), [], State.POST_PRINTING),
        (tick(6 + POST_PRINTING_TIME), ["StopCapture", "EndSession"], State.IDLE),
        (tick(6 + POST_PRINTING_TIME + 1), [], State.IDLE),
    ],
    "capture waits for layer 1": [
        (snapshot(0, "standby"), [], State.IDLE),
        (update(1, state="printing"), ["StartSession"], State.PRINTING),
        (tick(2), [], State.PRINTING),
        (layer(3, 0), [], State.PRINTING),
        (layer(4, 1), ["StartCapture"], State.PRINTING),
    ],
    "no layer info means no capture": [
        (snapshot(0, "standby"), [], State.IDLE),
        (
            update(1, state="printing", info={"current_layer": None}),
            ["StartSession"],
            State.PRINTING,
        ),
        (tick(2), [], State.PRINTING),
        (tick(3), [], State.PRINTING),
    ],
    "cancelled before layer 1 still captures post-print": [
        (snapshot(0, "standby"), [], State.IDLE),
        (update(1, state="printing"), ["StartSession"], State.PRINTING),
        (update(2, state="cancelled"), ["StartCapture"], State.POST_PRINTING),
    ],
    "new print during post-print": [
        (snapshot(0, "printing", layer=5), ["StartSession"], State.PRINTING),
        (tick(1), ["StartCapture"], State.PRINTING),
        (update(2, state="cancelled"), [], State.POST_PRINTING),
        (
            update(10, state="printing"),
            ["StopCapture", "EndSession", "StartSession"],
            State.PRINTING,
        ),
    ],
    "klippy shutdown mid-print, no phantom print afterwards": [
        (snapshot(0, "printing", layer=5), ["StartSession"], State.PRINTING),
        (klippy(1, KlippyState.SHUTDOWN), ["StartCapture"], State.POST_PRINTING),
        (tick(2), [], State.POST_PRINTING),
        (tick(1 + POST_PRINTING_TIME), ["StopCapture", "EndSession"], State.IDLE),
        (tick(2 + POST_PRINTING_TIME), [], State.IDLE),
        (klippy(80, KlippyState.READY), [], State.IDLE),
        (update(81, state="standby"), [], State.IDLE),
        (update(90, state="printing"), ["StartSession"], State.PRINTING),
    ],
    "klippy shutdown while paused": [
        (snapshot(0, "paused", layer=5), ["StartSession"], State.PAUSED),
        (klippy(1, KlippyState.SHUTDOWN), ["StartCapture"], State.POST_PRINTING),
        (tick(2), [], State.POST_PRINTING),
    ],
    "unknown print_stats state is ignored": [
        (snapshot(0, "standby"), [], State.IDLE),
        (update(1, state="not_a_real_state"), [], State.IDLE),
    ],
    "klippy disconnects while moonraker stays up": [
        (moonraker(0, True), [], State.UNKNOWN),
        (snapshot(0, "printing", layer=5), ["StartSession"], State.PRINTING),
        (klippy(1, KlippyState.DISCONNECTED), ["StartCapture"], State.POST_PRINTING),
    ],
    "moonraker disconnect within grace, same print continues": [
        (moonraker(0, True), [], State.UNKNOWN),
        (snapshot(0, "printing", layer=5), ["StartSession"], State.PRINTING),
        (tick(1), ["StartCapture"], State.PRINTING),
        (moonraker(10, False), [], State.PRINTING),
        (tick(10 + WS_GRACE_SECONDS - 1), [], State.PRINTING),
        (moonraker(10 + WS_GRACE_SECONDS - 1, True), [], State.PRINTING),
        (
            snapshot(
                10 + WS_GRACE_SECONDS - 1, "printing", layer=7, total_duration=90.0
            ),
            [],
            State.PRINTING,
        ),
        (tick(10 + 2 * WS_GRACE_SECONDS), [], State.PRINTING),
    ],
    "moonraker disconnect beyond grace ends the session": [
        (moonraker(0, True), [], State.UNKNOWN),
        (snapshot(0, "printing", layer=5), ["StartSession"], State.PRINTING),
        (tick(1), ["StartCapture"], State.PRINTING),
        (moonraker(10, False), [], State.PRINTING),
        (tick(10 + WS_GRACE_SECONDS - 1), [], State.PRINTING),
        (tick(10 + WS_GRACE_SECONDS), ["StopCapture", "EndSession"], State.IDLE),
        (tick(11 + WS_GRACE_SECONDS), [], State.IDLE),
    ],
    "moonraker disconnect during post-print beyond grace": [
        (moonraker(0, True), [], State.UNKNOWN),
        (snapshot(0, "printing", layer=5), ["StartSession"], State.PRINTING),
        (update(1, state="complete"), ["StartCapture"], State.POST_PRINTING),
        (moonraker(2, False), [], State.POST_PRINTING),
        (tick(2 + WS_GRACE_SECONDS), ["StopCapture", "EndSession"], State.IDLE),
    ],
    "second disconnect gets a full grace period again": [
        (moonraker(0, True), [], State.UNKNOWN),
        (snapshot(0, "printing", layer=5), ["StartSession"], State.PRINTING),
        (tick(1), ["StartCapture"], State.PRINTING),
        (moonraker(10, False), [], State.PRINTING),
        (tick(10 + WS_GRACE_SECONDS), ["StopCapture", "EndSession"], State.IDLE),
        (moonraker(200, True), [], State.IDLE),
        (snapshot(200, "standby", total_duration=0.0), [], State.IDLE),
        (update(300, state="printing"), ["StartSession"], State.PRINTING),
        (moonraker(400, False), [], State.PRINTING),
        (tick(401), [], State.PRINTING),
        (tick(400 + WS_GRACE_SECONDS - 1), [], State.PRINTING),
    ],
    "disconnect while idle does nothing": [
        (moonraker(0, True), [], State.UNKNOWN),
        (snapshot(0, "standby"), [], State.IDLE),
        (moonraker(10, False), [], State.IDLE),
        (tick(10 + 2 * WS_GRACE_SECONDS), [], State.IDLE),
    ],
    "reconnect reveals a different print": [
        (moonraker(0, True), [], State.UNKNOWN),
        (snapshot(0, "printing", layer=5), ["StartSession"], State.PRINTING),
        (tick(1), ["StartCapture"], State.PRINTING),
        (moonraker(10, False), [], State.PRINTING),
        (moonraker(20, True), [], State.PRINTING),
        (
            snapshot(
                20, "printing", layer=None, filename="b.gcode", total_duration=3.0
            ),
            ["StopCapture", "EndSession", "StartSession"],
            State.PRINTING,
        ),
        (layer(25, 1), ["StartCapture"], State.PRINTING),
    ],
    "reconnect reveals the print restarted with the same file": [
        (moonraker(0, True), [], State.UNKNOWN),
        (
            snapshot(0, "printing", layer=5, total_duration=500.0),
            ["StartSession"],
            State.PRINTING,
        ),
        (tick(1), ["StartCapture"], State.PRINTING),
        (moonraker(10, False), [], State.PRINTING),
        (moonraker(20, True), [], State.PRINTING),
        (
            snapshot(20, "printing", layer=1, total_duration=30.0),
            ["StopCapture", "EndSession", "StartSession", "StartCapture"],
            State.PRINTING,
        ),
    ],
    "new-print check only runs on the first update after reconnect": [
        (moonraker(0, True), [], State.UNKNOWN),
        (snapshot(0, "printing", layer=5), ["StartSession"], State.PRINTING),
        (tick(1), ["StartCapture"], State.PRINTING),
        (moonraker(10, False), [], State.PRINTING),
        (moonraker(20, True), [], State.PRINTING),
        (
            snapshot(20, "printing", layer=6, total_duration=40.0),
            [],
            State.PRINTING,
        ),
        (layer(30, 2), [], State.PRINTING),
    ],
    "new-print check is not run without a reconnect": [
        (snapshot(0, "printing", layer=5), ["StartSession"], State.PRINTING),
        (tick(1), ["StartCapture"], State.PRINTING),
        (update(2, filename="b.gcode"), [], State.PRINTING),
    ],
}


@pytest.mark.parametrize("steps", SCENARIOS.values(), ids=SCENARIOS.keys())
def test_scenario(sm, steps):
    for i, (msg, expected_actions, expected_state) in enumerate(steps):
        actions = sm.apply(msg)
        assert names(actions) == expected_actions, f"step {i}: {msg}"
        assert sm._state == expected_state, f"step {i}: {msg}"


def test_actions_share_the_session_id(sm):
    actions = []
    for msg in [
        snapshot(0, "standby"),
        update(1, state="printing"),
        layer(2, 1),
        update(3, state="complete"),
        tick(3 + POST_PRINTING_TIME),
    ]:
        actions += sm.apply(msg)

    start = next(a for a in actions if isinstance(a, StartSession))
    capture = next(a for a in actions if isinstance(a, StartCapture))
    end = next(a for a in actions if isinstance(a, EndSession))
    assert start.session_id == capture.session_id == end.session_id


def test_new_session_gets_a_new_id(sm):
    actions = []
    for msg in [
        snapshot(0, "printing", layer=5),
        update(1, state="cancelled"),
        update(2, state="printing"),
    ]:
        actions += sm.apply(msg)

    first, second = [a for a in actions if isinstance(a, StartSession)]
    ended = next(a for a in actions if isinstance(a, EndSession))
    assert first.session_id != second.session_id
    assert ended.session_id == first.session_id


def test_session_started_at_uses_event_time(sm):
    sm.apply(snapshot(0, "standby"))
    (start,) = sm.apply(update(42, state="printing"))
    assert start.started_at == at(42)


def test_stop_capture_comes_before_end_session(sm):
    for msg in [snapshot(0, "printing", layer=5), tick(1), update(2, state="complete")]:
        sm.apply(msg)
    actions = sm.apply(tick(2 + POST_PRINTING_TIME))
    assert [type(a) for a in actions] == [StopCapture, EndSession]
