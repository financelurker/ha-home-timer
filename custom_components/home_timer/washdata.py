"""Stations that follow a WashData device (B19): a washer, dryer or dishwasher WashData watches.

WashData (``ha_washdata``) recognises the program, the phase and the time left; Home
Timer adds a timer that rings until acknowledged, with overtime, reminders and Undo.
Nothing of WashData is imported: its entities are found in the entity registry by the
chosen device, platform ``ha_washdata`` and their unique id ``<entry_id>_<key>`` – entity
ids depend on the device name and the system language, so they are never guessed.

While a cycle runs the station has an open timer (no end of its own, like a power
station that rings when done); it finishes when WashData says the cycle is done.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .const import BY_QUIET, REASON_INTERRUPTED, REASON_POWER_OFF, STATUS_ACTIVE, STATUS_RINGING
from .stations import ON_DONE_SHOW, WASHDATA_DOMAIN, Station

if TYPE_CHECKING:
    from .engine import AreaTimers

WASHDATA_SOURCE = {"home_timer": "washdata"}

# WashData's entities a station reads, by their key (the end of the unique id)
KEY_STATE = "washer_state"
KEY_PROGRAM = "washer_program"
KEY_REMAINING = "time_remaining"  # minutes
KEY_TOTAL = "total_duration"  # minutes: elapsed + remaining
KEY_PROGRESS = "cycle_progress"  # %
KEY_PHASE = "current_phase"
KEY_POWER = "current_power"  # W
KEYS = (KEY_STATE, KEY_PROGRAM, KEY_REMAINING, KEY_TOTAL, KEY_PROGRESS, KEY_PHASE, KEY_POWER)

# WashData's states (sensor <device>_state) and what they mean for the station. A cycle is
# in progress as WashData counts it (its CYCLE_IN_PROGRESS_STATES): "starting" is not yet a
# cycle – a false start falls back to where it came from, often right after "finished".
RUNNING = frozenset({"running", "ending"})
PAUSED = frozenset({"paused", "user_paused"})
CYCLE = RUNNING | PAUSED
DONE = frozenset({"finished", "clean", "anti_wrinkle"})
INTERRUPTED = frozenset({"interrupted", "force_stopped"})
OFF = frozenset({"off", "idle", "delay_wait"})
# what WashData's program sensor shows when there is no program (yet)
NO_PROGRAM = frozenset({"off", "detecting...", "starting", "restored...", "unknown", "none"})


def washdata_entities(hass: HomeAssistant, device_id: str) -> dict[str, str]:
    """WashData's entities of the device, by key (only those found)."""
    found: dict[str, str] = {}
    for entry in er.async_entries_for_device(er.async_get(hass), device_id, include_disabled_entities=False):
        if entry.platform != WASHDATA_DOMAIN or entry.config_entry_id is None:
            continue
        prefix = f"{entry.config_entry_id}_"
        key = entry.unique_id[len(prefix):] if entry.unique_id.startswith(prefix) else None
        if key in KEYS:
            found[key] = entry.entity_id
    return found


def is_washdata_device(hass: HomeAssistant, device_id: str) -> bool:
    """A device WashData watches (it has WashData's state sensor)."""
    return KEY_STATE in washdata_entities(hass, device_id)


def _number(state: Any) -> float | None:
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, ""):
        return None
    try:
        return float(state.state)
    except (TypeError, ValueError):
        return None


def _text(state: Any) -> str | None:
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, ""):
        return None
    return str(state.state)


def _program(state: Any) -> str | None:
    """The recognised program, or None while WashData shows none (off, detecting …)."""
    text = _text(state)
    return None if text is None or text.casefold() in NO_PROGRAM else text


def _phases(state: Any) -> list[dict[str, Any]]:
    """The phases drawn for the program in WashData's phase editor (its program sensor's
    ``phase_ranges``): name, start and end in minutes into the program."""
    raw = state.attributes.get("phase_ranges") if state is not None else None
    phases = []
    for item in raw if isinstance(raw, list) else []:
        try:
            name, start, end = str(item["name"]).strip(), float(item["start"]), float(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if name and end > start:
            phases.append({"name": name, "start": start, "end": end})
    return phases


class WashDataFollower:
    """Follows a WashData device: starts the station's open timer when a cycle starts,
    finishes it when the cycle is done, cancels it when the cycle is interrupted.

    Shaped like a power station's watcher where the engine asks it something: ``running``,
    ``timer_id`` (restore), ``stop()``, ``keep_curve()``."""

    def __init__(self, engine: AreaTimers, station: Station) -> None:
        assert station.washdata is not None
        self.engine = engine
        self.station = station
        self.config = station.washdata
        self.entities: dict[str, str] = {}
        self.timer_id: str | None = None
        self.state: str | None = None  # WashData's state, None while unavailable
        self.in_cycle = False  # a cycle goes on (kept while WashData is unavailable for a moment)
        self.program: str | None = None  # the cycle's program as last known (it is gone when it ends)
        # the minutes left as shown: WashData's estimate jumps back and forth, so the lowest so far
        # holds until a lower one comes – or WashData recognises another program
        self.held: float | None = None
        self.held_at: datetime | None = None  # when WashData reported the held minutes
        self.held_program: str | None = None
        self._fresh = False  # the program just changed: its next minutes count, higher or not
        self._unsubs: list[CALLBACK_TYPE] = []

    # ------------------------------------------------------------ life cycle

    @callback
    def start(self) -> None:
        hass = self.engine.hass
        self.entities = washdata_entities(hass, self.config.device)
        if self.entities:
            self._unsubs.append(async_track_state_change_event(hass, list(self.entities.values()), self._changed))
        timer = self._ours()
        self.timer_id = timer.id if timer is not None else None
        self._follow(late=True)

    @callback
    def stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    def keep_curve(self) -> None:
        """Nothing to keep: WashData stores its own cycles."""

    # ------------------------------------------------------------- reading

    @property
    def running(self) -> bool:
        """A cycle is going on (running, paused or ending; also while WashData is unavailable meanwhile)."""
        return self.in_cycle

    def value(self, key: str) -> Any:
        return self.engine.hass.states.get(self.entities[key]) if key in self.entities else None

    def _hold(self, *, reading: bool = False) -> None:
        """Take WashData's minutes left if they are lower than those shown, or the program changed
        (then also its next reading: WashData may update the program and the minutes in either order).
        ``reading``: the minutes left just changed."""
        state = self.value(KEY_REMAINING)
        remaining = _number(state)
        if not self.in_cycle or remaining is None:
            return
        program = _program(self.value(KEY_PROGRAM))
        changed = program != self.held_program
        if self.held is None or remaining < self.held or changed or (reading and self._fresh):
            self._fresh = changed and self.held is not None
            self.held, self.held_at, self.held_program = remaining, state.last_changed.replace(microsecond=0), program

    def attributes(self) -> dict[str, Any]:
        """What the station's sensor shows of WashData (for the station card and automations)."""
        remaining = self.held if self.in_cycle else None
        total = _number(self.value(KEY_TOTAL))
        return {
            "washdata_state": self.state,
            "program": (_program(self.value(KEY_PROGRAM)) or self.program) if self.running else None,
            "phase": _program(self.value(KEY_PHASE)),
            "phases": _phases(self.value(KEY_PROGRAM)) if self.running else [],
            "remaining_minutes": remaining,
            "total_minutes": total,
            "progress": _number(self.value(KEY_PROGRESS)),
            "power": _number(self.value(KEY_POWER)),
        }

    def expected_end(self) -> datetime | None:
        """WashData's estimate while a cycle runs (None without one, and while paused): the held
        minutes from when WashData reported them, so the end does not move with every reading."""
        if self.held is None or self.held_at is None or self.state not in RUNNING:
            return None
        return self.held_at + timedelta(minutes=self.held)

    def _ours(self) -> Any:
        timer = self.engine.timer_at(self.station.id)
        return timer if timer is not None and timer.source == WASHDATA_SOURCE else None

    # ------------------------------------------------------------ following

    @callback
    def _changed(self, event: Event) -> None:
        if event.data.get("entity_id") == self.entities.get(KEY_STATE):
            self._follow()
        else:
            program = _program(self.value(KEY_PROGRAM))
            if program and self.running:
                self.program = program
            self._hold(reading=event.data.get("entity_id") == self.entities.get(KEY_REMAINING))
            self.engine.notify_power()  # program, phase, time left: the station's sensor shows them

    @callback
    def _follow(self, *, late: bool = False) -> None:
        """WashData's state changed (or the area started: ``late``)."""
        self.state = _text(self.value(KEY_STATE))
        timer = self._ours()
        if self.state is None:  # WashData unavailable: wait, keep what there is
            self.engine.notify_power()
            return
        new_cycle = self.state in CYCLE and not self.in_cycle
        self.in_cycle = self.state in CYCLE
        if new_cycle:
            self.program = None
            self.held = self.held_at = self.held_program = None
            self._fresh = False
        self._hold()
        program = _program(self.value(KEY_PROGRAM))
        if program and (self.in_cycle or self.state in DONE):
            self.program = program
        if self.in_cycle:
            # a timer only when the cycle begins (after a reload: when there is none): "Don't ring"
            # holds for the rest of the cycle; a last end still ringing is replaced
            if new_cycle and (timer is None or timer.status != STATUS_ACTIVE):
                timer = self.engine.start(self.station.name, 0, station=self.station.id, open_ended=True, source=WASHDATA_SOURCE)
            self.timer_id = timer.id if timer is not None and timer.status == STATUS_ACTIVE else None
        elif self.state in DONE:
            if timer is not None and timer.status == STATUS_ACTIVE:
                self._done(timer, late=late)
        elif self.state in INTERRUPTED:
            if timer is not None and timer.status == STATUS_ACTIVE:
                self.engine.cancel(timer.id, reason=REASON_INTERRUPTED)
        elif self.state in OFF and timer is not None and timer.status == STATUS_ACTIVE:
            # the end was missed (e.g. WashData went from finished to idle while the area was away)
            self.engine.cancel(timer.id, reason=REASON_POWER_OFF)
        if not self.in_cycle:
            self.timer_id = timer.id if timer is not None and timer.status == STATUS_RINGING else None
        self.engine.notify_power()

    def _done(self, timer: Any, *, late: bool) -> None:
        seconds = (dt_util.utcnow() - timer.started_at).total_seconds()
        self.engine.record_power_run(self.station.id, seconds, program=self.program)
        self.engine.finish(timer.id, trigger="washdata", program=self.program, late=late)
        if self.config.on_done == ON_DONE_SHOW and timer.id in self.engine.timers:
            self.engine.acknowledge(timer.id, by=BY_QUIET)
        self.program = None
