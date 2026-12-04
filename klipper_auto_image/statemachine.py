import dataclasses
import datetime
from uuid import uuid4

from klipper_auto_image import custom_logger as logger
from klipper_auto_image.utils import (
    ACTIVE,
    Action,
    EndSession,
    JobStateUpdate,
    KlippyStateUpdate,
    MissingType,
    MoonrakerConnected,
    StartCapture,
    StartSession,
    State,
    StateMachineMemory,
    StateMachineUpdate,
    StopCapture,
    SubscriptionResponse,
    SubscriptionUpdate,
    Tick,
)


def normalise_state_update(update):
    if isinstance(update, Tick):
        return StateMachineUpdate(registered_time=update.registered_time)

    if isinstance(update, JobStateUpdate):
        return StateMachineUpdate(
            job_state=update.job_state,
            registered_time=update.registered_time,
        )
    if isinstance(update, KlippyStateUpdate):
        return StateMachineUpdate(
            klippy_state=update.klippy_state,
            registered_time=update.registered_time,
        )
    if isinstance(update, (SubscriptionUpdate, SubscriptionResponse)):
        return StateMachineUpdate(
            registered_time=update.registered_time,
            moonraker_time=update.moonraker_time,
            objects=update.objects,
        )
    if isinstance(update, MoonrakerConnected):
        return StateMachineUpdate(
            registered_time=update.registered_time,
            moonraker_connected=update.connection_up,
        )


WS_GRACE_SECONDS = 60


class PrinterStateMachine:
    def __init__(self, post_printing_time: int):
        self._memory = StateMachineMemory()
        self._post_capture_duration = datetime.timedelta(seconds=post_printing_time)
        self._ws_grace_time = datetime.timedelta(seconds=WS_GRACE_SECONDS)
        self._state = State.UNKNOWN
        self._capturing = False
        self._session_id = None
        self._ws_reconnect_deadline = None
        self._post_capture_deadline = None
        self._check_new_print_on_next_update = False
        self._handler = {
            State.UNKNOWN: self._on_unknown,
            State.IDLE: self._on_idle,
            State.PRINTING: self._on_printing,
            State.PAUSED: self._on_paused,
            State.POST_PRINTING: self._on_post_printing,
        }

    def apply(self, update) -> list[Action]:
        logger.debug("Applying the following to printer state machine: %s", update)
        normalised_update = normalise_state_update(update)
        if normalised_update is None:
            return []
        actions = self._update(normalised_update)
        return actions

    def _update(self, update: StateMachineUpdate):
        old = self._memory
        new = dataclasses.replace(self._memory, **update.changes())
        self._memory = new
        return self._decide(old, new, update.registered_time)

    def _decide(self, old, new, time_):
        self._track_moonraker_connection(old, new)
        actions = self._new_print_after_reconnect(old, new, time_)
        actions += self._moonraker_grace_period(new, time_)
        actions += self._handler[self._state](old, new, time_)
        return actions

    def _transition(self, new_state: State, reason, time_):
        # Changes the internal state of the statemachine and returns the entry action of the new state
        logger.debug("State change: %s-->%s, (%s)", self._state, new_state, reason)
        self._state = new_state
        if new_state == State.POST_PRINTING:
            self._post_capture_deadline = time_ + self._post_capture_duration
            return self._start_capture(time_)
        elif new_state == State.IDLE:
            return self._stop_capture() + self._end_session()
        elif new_state == State.PAUSED:
            # return self._stop_capture() # will currently capture during pause
            pass
        return []

    def _start_capture(self, time_):
        if self._session_id is None:
            logger.error("No session started before capture start")
            return []
        if not self._capturing:
            self._capturing = True
            return [StartCapture(self._session_id, time_)]
        return []

    def _stop_capture(self):
        if self._capturing:
            self._capturing = False
            return [StopCapture()]
        return []

    def _start_session(self, time_):
        if self._session_id is not None:
            logger.warning("Starting new session but session already active")
        self._session_id = uuid4()
        return [StartSession(self._session_id, time_)]

    def _end_session(self):
        if self._session_id is not None:
            ret = [EndSession(self._session_id)]
            self._session_id = None
            self._post_capture_deadline = None
            return ret
        return []

    def _restart_session(self, time_):
        return self._stop_capture() + self._end_session() + self._start_session(time_)

    def _looks_like_different_print(self, old, new):
        """
        Returns true if
        the filename of the current printjob has changed, OR
        the layer stats of the current printjob moved backwards, OR
        the duration of the current printjob moved backwards
        """

        filename_changed = False
        if self._valid(old.filename) and self._valid(new.filename):
            filename_changed = old.filename != new.filename

        layer_restart = False
        if self._valid(old.current_layer) and self._valid(new.current_layer):
            layer_restart = old.current_layer > new.current_layer

        total_duration_restart = False
        if self._valid(old.total_duration) and self._valid(new.total_duration):
            total_duration_restart = old.total_duration > new.total_duration

        print_duration_restart = False
        if self._valid(old.print_duration) and self._valid(new.print_duration):
            print_duration_restart = old.print_duration > new.print_duration

        return (
            filename_changed
            or layer_restart
            or total_duration_restart
            or print_duration_restart
        )

    def _print_stats_changed(self, old, new):
        return any(
            getattr(old, name) != getattr(new, name)
            for name in (
                "job_state",
                "filename",
                "current_layer",
                "total_duration",
                "print_duration",
            )
        )

    def _valid(self, var):
        return var not in [None, MissingType.MISSING]

    def _track_moonraker_connection(self, old, new):
        # Moonraker reconnect, check whether we have a new print on next update
        # The if below will be true whenever we receive a moonraker_connected update,
        # iff the previous update was not a moonraker_connected update
        if old.moonraker_connected is not True and new.moonraker_connected is True:
            self._check_new_print_on_next_update = True
        # Moonraker connected, clearing deadline
        if new.moonraker_connected is True:
            self._ws_reconnect_deadline = None

    def _new_print_after_reconnect(self, old, new, time_):
        # Checking the first update that changes the print stats,
        # usually the snapshot received after subscribing
        if not (
            self._check_new_print_on_next_update and self._print_stats_changed(old, new)
        ):
            return []
        self._check_new_print_on_next_update = False
        if self._state in (
            State.PRINTING,
            State.PAUSED,
        ) and self._looks_like_different_print(old, new):
            logger.info("New print detected after reconnecting to Moonraker")
            return self._restart_session(time_)
        return []

    def _moonraker_grace_period(self, new, time_):
        if new.moonraker_connected is not False or self._state not in ACTIVE:
            return []
        if self._ws_reconnect_deadline is None:
            self._ws_reconnect_deadline = time_ + self._ws_grace_time
            return []
        if time_ >= self._ws_reconnect_deadline:
            self._ws_reconnect_deadline = None
            return self._transition(
                State.IDLE, "moonraker disconnected for longer than grace period", time_
            )
        return []

    def _on_unknown(self, old, new, time_):
        if new.job_ended:
            return self._transition(State.IDLE, new.job_state, time_)
        if new.job_printing:
            return self._start_session(time_) + self._transition(
                State.PRINTING, new.job_state, time_
            )
        if new.job_paused:
            return self._start_session(time_) + self._transition(
                State.PAUSED, new.job_state, time_
            )
        return []

    def _on_idle(self, old, new, time_):
        if new.job_state != old.job_state:
            if new.job_printing:
                return self._start_session(time_) + self._transition(
                    State.PRINTING, new.job_state, time_
                )
            if new.job_paused:
                return self._start_session(time_) + self._transition(
                    State.PAUSED, new.job_state, time_
                )
        return []

    def _on_printing(self, old, new, time_):
        if new.klippy_down:
            return self._transition(State.POST_PRINTING, new.klippy_state, time_)
        if new.job_ended:
            return self._transition(State.POST_PRINTING, new.job_state, time_)
        if new.job_paused:
            return self._transition(State.PAUSED, new.job_state, time_)
        if self._valid(new.current_layer) and new.current_layer > 0:
            return self._start_capture(time_)
        return []

    def _on_paused(self, old, new, time_):
        if new.klippy_down:
            return self._transition(State.POST_PRINTING, new.klippy_state, time_)
        if new.job_ended:
            return self._transition(State.POST_PRINTING, new.job_state, time_)
        if new.job_printing:
            return self._transition(State.PRINTING, new.job_state, time_)

        return []

    def _on_post_printing(self, old, new, time_):
        if new.job_state != old.job_state:
            if new.job_printing:
                return self._restart_session(time_) + self._transition(
                    State.PRINTING, new.job_state, time_
                )
            if new.job_paused:
                return self._restart_session(time_) + self._transition(
                    State.PAUSED, new.job_state, time_
                )
        if self._post_capture_deadline is None:
            logger.error("No post printing deadline active")
        elif time_ >= self._post_capture_deadline:
            self._post_capture_deadline = None
            return self._transition(State.IDLE, new.job_state, time_)
        return []

    @property
    def state(self):
        return self._state
