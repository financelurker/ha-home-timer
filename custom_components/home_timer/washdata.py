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


CLOSE_MINUTES = 2  # a low end and WashData's value this close (or within CLOSE_SHARE) show as one number
CLOSE_SHARE = 0.1
REANCHOR_AFTER = timedelta(minutes=10)  # WashData higher for this long: its value again


class Estimate:
    """WashData's minutes left, steadied: they jump back and forth.

    - A lower reading is taken: the low end.
    - The low end counts down with the clock while the cycle runs (not while paused).
    - A higher reading shows as a range, low end – WashData's value (one number when close).
    - Higher for 10 minutes, the low end down to 0, or another program: WashData's value again.
    """

    def __init__(self) -> None:
        self.low: float | None = None  # minutes, as of low_at
        self.low_at: datetime | None = None  # None: not counting (paused)
        self.high: float | None = None  # WashData's last reading
        self.high_at: datetime | None = None  # when WashData's minutes last changed, or the cycle went on
        self.above_since: datetime | None = None  # since when WashData is clearly above the low end
        self.paused_at: datetime | None = None
        self.program: str | None = None  # the last real program (a flicker to none is no change)
        self.fresh = False  # another program was just recognised: its next minutes count too

    def low_now(self, now: datetime) -> float | None:
        if self.low is None:
            return None
        if self.low_at is None:
            return self.low
        return max(0.0, self.low - (now - self.low_at).total_seconds() / 60)

    def reading(self, minutes: float | None, program: str | None, now: datetime, *, counting: bool, changed_at: datetime) -> None:
        """WashData's minutes (and program) as they are now; ``counting``: the cycle runs (not paused)."""
        self.pause(now, counting=counting)
        if minutes is None:
            return
        new_minutes = minutes != self.high
        if new_minutes:
            self.high, self.high_at = minutes, max(changed_at, self.high_at or changed_at)
        # another program: also the first one recognised after none ("detecting …")
        other_program = program is not None and program != self.program and self.low is not None
        if program is not None:
            self.program = program
        low = self.low_now(now)
        # WashData may change the program and the minutes in either order: after another
        # program, its next minutes count too
        fresh, self.fresh = self.fresh and new_minutes, other_program or (self.fresh and not new_minutes)
        if low is None or other_program or fresh or minutes <= low or low <= 0:
            self._anchor(minutes, now, counting)
        elif minutes - low <= max(CLOSE_MINUTES, CLOSE_SHARE * minutes):
            self.above_since = None  # close: not "higher" (yet)
        elif self.above_since is None:
            self.above_since = now
        elif now - self.above_since >= REANCHOR_AFTER:
            self._anchor(minutes, now, counting)

    def pause(self, now: datetime, *, counting: bool) -> None:
        """The cycle paused (the low end stops) or went on (it counts again; WashData's minutes from now)."""
        if counting and self.low is not None and self.low_at is None:
            self.low_at = now
            self.high_at = now if self.high_at is None or self.high_at < now else self.high_at
            if self.above_since is not None and self.paused_at is not None:
                self.above_since += now - self.paused_at  # a pause does not count towards the 10 minutes
            self.paused_at = None
        elif not counting and self.low_at is not None:
            self.low, self.low_at, self.paused_at = self.low_now(now), None, now

    def _anchor(self, minutes: float, now: datetime, counting: bool) -> None:
        self.low, self.low_at, self.above_since = minutes, now if counting else None, None

    def shown(self, now: datetime) -> tuple[float | None, float | None]:
        """(low end, WashData's value – at least the low end); shown as one number when close."""
        low = self.low_now(now)
        if low is None:
            return None, None
        high = self.high if self.high is not None and self.high > low else low
        return round(low, 1), round(high, 1)

    def end(self) -> datetime | None:
        """The later end: WashData's minutes from when they last changed (or the cycle went on)."""
        if self.high is None or self.high_at is None:
            return None
        return self.high_at.replace(microsecond=0) + timedelta(minutes=self.high)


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
        self.estimate = Estimate()  # WashData's minutes left, steadied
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

    def _read_minutes(self) -> None:
        """Pass WashData's minutes left (and program) to the estimate (not while WashData is
        unavailable: the low end goes on as it was)."""
        if not self.in_cycle or self.state is None:
            return
        state = self.value(KEY_REMAINING)
        self.estimate.reading(
            _number(state),
            _program(self.value(KEY_PROGRAM)),
            dt_util.utcnow(),
            counting=self.state in RUNNING,
            changed_at=state.last_changed if state is not None else dt_util.utcnow(),
        )

    def attributes(self) -> dict[str, Any]:
        """What the station's sensor shows of WashData (for the station card and automations)."""
        now = dt_util.utcnow()
        low, high = self.estimate.shown(now) if self.in_cycle else (None, None)
        total = _number(self.value(KEY_TOTAL))
        return {
            "washdata_state": self.state,
            "program": (_program(self.value(KEY_PROGRAM)) or self.program) if self.running else None,
            "phase": _program(self.value(KEY_PHASE)),
            "phases": _phases(self.value(KEY_PROGRAM)) if self.running else [],
            # minutes left as of remaining_min_at: the low end and WashData's value (one number when
            # close, on the card); the low end counts down from then (remaining_min_at: none while paused)
            "remaining_min": low,
            "remaining_max": high,
            "remaining_min_at": now.isoformat() if low is not None and self.estimate.low_at is not None else None,
            "total_minutes": total,
            "progress": _number(self.value(KEY_PROGRESS)),
            "power": _number(self.value(KEY_POWER)),
        }

    def expected_end(self) -> datetime | None:
        """The later end of the estimate (WashData's minutes), none while paused."""
        return self.estimate.end() if self.state in RUNNING else None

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
            self._read_minutes()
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
            self.estimate = Estimate()
        self._read_minutes()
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
