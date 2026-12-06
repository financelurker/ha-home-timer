"""Stations that follow a WashData device (B19): WashData's entities stand in, found by device and unique id."""

from __future__ import annotations

from types import MappingProxyType

import pytest
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.home_timer.const import DOMAIN
from custom_components.home_timer.panel.edit import check_station

from .conftest import tick
from .test_engine import events

WASHER = "sensor.kitchen_washer"
# German entity ids on purpose: Home Timer must not go by name
STATE = "sensor.waschmaschine_zustand"
PROGRAM = "sensor.waschmaschine_programm"
REMAINING = "sensor.waschmaschine_verbleibende_zeit"
PHASE = "sensor.waschmaschine_aktuelle_phase"


async def washdata_device(hass: HomeAssistant) -> str:
    """A WashData device with its entities, as WashData registers them."""
    entry = MockConfigEntry(domain="ha_washdata", title="Waschmaschine")
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={("ha_washdata", entry.entry_id)})
    registry = er.async_get(hass)
    for key, entity_id in (("washer_state", STATE), ("washer_program", PROGRAM), ("time_remaining", REMAINING), ("current_phase", PHASE)):
        object_id = entity_id.split(".", 1)[1]
        registry.async_get_or_create("sensor", "ha_washdata", f"{entry.entry_id}_{key}", suggested_object_id=object_id,
                                     config_entry=entry, device_id=device.id)
    hass.states.async_set(STATE, "off")
    return device.id


async def add_washdata_station(hass, entry, device_id, on_done="ring") -> str:
    data = {"icon": None, "presets": [], "mode": "washdata", "washdata": {"device": device_id, "on_done": on_done}}
    subentry = ConfigSubentry(data=MappingProxyType(data), subentry_type="station", title="Washer", unique_id=None)
    hass.config_entries.async_add_subentry(entry, subentry)
    await hass.async_block_till_done()
    return subentry.subentry_id


async def washdata(hass, state, **values) -> None:
    for entity_id, value in values.items():
        hass.states.async_set({"program": PROGRAM, "remaining": REMAINING, "phase": PHASE}[entity_id], str(value))
    hass.states.async_set(STATE, state)
    await hass.async_block_till_done()


async def test_a_cycle_rings_when_done(hass: HomeAssistant, kitchen, freezer) -> None:
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    ev = events(hass)
    attrs = hass.states.get(WASHER).attributes
    assert hass.states.get(WASHER).state == "idle" and attrs["by_washdata"] is True and attrs["manual_controls"] is False
    assert hass.states.get("switch.kitchen_washer_custom_timer") is None  # nothing to start by hand
    await washdata(hass, "starting")
    assert hass.states.get(WASHER).state == "idle"  # not a cycle yet, as for WashData
    await washdata(hass, "running")
    assert hass.states.get(WASHER).state == "active" and hass.states.get(WASHER).attributes["remaining"] is None
    assert hass.states.get("binary_sensor.kitchen_washer_running").state == "on"
    await washdata(hass, "running", program="Baumwolle 60", remaining=72, phase="Spülen")
    attrs = hass.states.get(WASHER).attributes
    assert attrs["program"] == "Baumwolle 60" and attrs["phase"] == "Spülen" and attrs["remaining_min"] == attrs["remaining_max"] == 72
    assert attrs["washdata_state"] == "running"
    assert hass.states.get("sensor.kitchen_washer_timer_end").state not in ("unknown", "unavailable")  # WashData's estimate
    await washdata(hass, "paused")
    assert hass.states.get(WASHER).state == "active"  # an open timer: WashData's pause shows as its state
    await tick(hass, freezer, 3600)
    await washdata(hass, "finished")
    state = hass.states.get(WASHER)
    assert state.state == "ringing"
    assert ev["finished"][0].data["trigger"] == "washdata" and ev["finished"][0].data["program"] == "Baumwolle 60"
    assert state.attributes["last_program"] == "Baumwolle 60" and state.attributes["last_run"] == pytest.approx(3600, abs=2)
    await washdata(hass, "clean")  # still done: nothing new
    assert len(ev["finished"]) == 1
    await hass.services.async_call("button", "press", {"entity_id": "button.kitchen_washer_stop"}, blocking=True)
    assert hass.states.get(WASHER).state == "idle"


async def test_only_show_the_end(hass: HomeAssistant, kitchen) -> None:
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device, on_done="show")
    ev = events(hass)
    await washdata(hass, "running")
    await washdata(hass, "finished")
    assert hass.states.get(WASHER).state == "idle"
    assert ev["finished"] and ev["acknowledged"][0].data["by"] == "quiet"


async def test_an_interrupted_cycle_does_not_ring(hass: HomeAssistant, kitchen) -> None:
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    ev = events(hass)
    await washdata(hass, "running")
    await washdata(hass, "force_stopped")
    assert hass.states.get(WASHER).state == "idle"
    assert ev["cancelled"][0].data["reason"] == "interrupted" and not ev["finished"]


async def test_dont_ring_and_undo_while_it_runs(hass: HomeAssistant, kitchen) -> None:
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    await washdata(hass, "running")
    timer_id = hass.states.get(WASHER).attributes["timer_id"]
    await hass.services.async_call(DOMAIN, "cancel", {"timer_id": timer_id}, blocking=True)
    await washdata(hass, "running", phase="Schleudern")  # still running: no new timer of its own
    assert hass.states.get(WASHER).state == "idle"
    await hass.services.async_call(DOMAIN, "restore", {"timer_id": timer_id}, blocking=True, return_response=True)
    await hass.async_block_till_done()
    await washdata(hass, "finished")
    assert hass.states.get(WASHER).state == "ringing"


async def test_a_cycle_going_on_after_a_reload(hass: HomeAssistant, kitchen) -> None:
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    await washdata(hass, "running")
    timer_id = hass.states.get(WASHER).attributes["timer_id"]
    await hass.config_entries.async_reload(kitchen.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(WASHER).attributes["timer_id"] == timer_id  # the same timer, not a second one
    await hass.config_entries.async_unload(kitchen.entry_id)
    hass.states.async_set(STATE, "finished")  # done while the area was away
    await hass.config_entries.async_setup(kitchen.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get(WASHER)
    assert state.state == "ringing"


def test_the_panel_checks_the_washdata_device() -> None:
    _, data, errors = check_station({"name": "Washer", "mode": "washdata", "washdata": {}}, [])
    assert errors == {"washdata.device": "washdata_device_required"}
    _, data, errors = check_station(
        {"name": "Washer", "mode": "washdata", "washdata": {"device": "x", "on_done": "show"}}, [], None, lambda d: False
    )
    assert errors == {"washdata.device": "unknown_washdata_device"}
    _, data, errors = check_station(
        {"name": "Washer", "mode": "washdata", "washdata": {"device": "x", "on_done": "loud"}}, [], None, lambda d: True
    )
    assert errors == {"washdata.on_done": "invalid"} and data["washdata"] == {"device": "x", "on_done": "ring"}


async def test_the_panel_lists_what_it_reads(hass: HomeAssistant, kitchen) -> None:
    from custom_components.home_timer.panel.view import area_view
    from custom_components.home_timer.washdata import washdata_entities

    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    station = area_view(hass, kitchen)["stations"][0]
    assert station["mode"] == "washdata" and station["washdata"] == {"device": device, "on_done": "ring"}
    found = washdata_entities(hass, device)
    assert found["washer_state"] == STATE and found["time_remaining"] == REMAINING


async def test_restore_needs_the_cycle(hass: HomeAssistant, kitchen) -> None:
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    await washdata(hass, "running")
    timer_id = hass.states.get(WASHER).attributes["timer_id"]
    await hass.services.async_call(DOMAIN, "cancel", {"timer_id": timer_id}, blocking=True)
    await washdata(hass, "idle")
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "restore", {"timer_id": timer_id}, blocking=True, return_response=True)


async def test_program_placeholders_and_phases(hass: HomeAssistant, kitchen) -> None:
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    await washdata(hass, "running", program="detecting...")
    assert hass.states.get(WASHER).attributes["program"] is None  # WashData has none yet
    phases = [{"name": "Waschen", "start": 0, "end": 70, "description": ""}, {"name": "Spülen", "start": 70, "end": 115},
              {"name": "", "start": 115, "end": 120}, {"name": "kaputt", "start": "x", "end": 1}]
    hass.states.async_set(PROGRAM, "Baumwolle 60", {"phase_ranges": phases})
    await washdata(hass, "running")
    attrs = hass.states.get(WASHER).attributes
    assert attrs["program"] == "Baumwolle 60"
    assert attrs["phases"] == [{"name": "Waschen", "start": 0.0, "end": 70.0}, {"name": "Spülen", "start": 70.0, "end": 115.0}]
    await washdata(hass, "finished")
    await hass.services.async_call("button", "press", {"entity_id": "button.kitchen_washer_stop"}, blocking=True)
    await washdata(hass, "idle", program="off")
    attrs = hass.states.get(WASHER).attributes
    assert attrs["program"] is None and attrs["phases"] == [] and attrs["last_program"] == "Baumwolle 60"
    await washdata(hass, "running", program="detecting...")  # the next cycle: not the last one's program
    assert hass.states.get(WASHER).attributes["program"] is None


async def test_a_false_start_after_the_end_does_not_ring_again(hass: HomeAssistant, kitchen) -> None:
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    ev = events(hass)
    await washdata(hass, "running")
    await washdata(hass, "finished")
    await hass.services.async_call("button", "press", {"entity_id": "button.kitchen_washer_stop"}, blocking=True)
    await washdata(hass, "starting")  # standby power near the threshold: WashData probes and falls back
    await washdata(hass, "finished")
    assert hass.states.get(WASHER).state == "idle"
    assert len(ev["finished"]) == 1 and len(ev["started"]) == 1
    assert hass.states.get("sensor.kitchen_washer_runs").state == "1"


async def test_dont_ring_holds_for_the_whole_cycle(hass: HomeAssistant, kitchen) -> None:
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    ev = events(hass)
    await washdata(hass, "running")
    await hass.services.async_call(DOMAIN, "cancel", {"timer_id": hass.states.get(WASHER).attributes["timer_id"]}, blocking=True)
    for state in ("paused", "running", "unavailable", "running", "ending", "finished"):
        await washdata(hass, state)
    assert hass.states.get(WASHER).state == "idle" and not ev["finished"] and len(ev["started"]) == 1


async def test_a_new_cycle_while_the_last_end_rings(hass: HomeAssistant, kitchen) -> None:
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    ev = events(hass)
    await washdata(hass, "running")
    await washdata(hass, "finished")
    await washdata(hass, "idle")  # nobody stopped it
    assert hass.states.get(WASHER).state == "ringing"
    await washdata(hass, "running")
    assert hass.states.get(WASHER).state == "active" and ev["cancelled"][-1].data["reason"] == "replaced"
    await washdata(hass, "finished")
    assert len(ev["finished"]) == 2


async def test_the_end_follows_washdatas_minutes_not_every_reading(hass: HomeAssistant, kitchen, freezer) -> None:
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    await washdata(hass, "running", remaining=30)
    end = hass.states.get("sensor.kitchen_washer_timer_end").state
    await tick(hass, freezer, 3)
    await washdata(hass, "running", phase="Spülen")  # another reading, same minutes left
    assert hass.states.get("sensor.kitchen_washer_timer_end").state == end
    await washdata(hass, "paused")
    assert hass.states.get("sensor.kitchen_washer_timer_end").state == "unknown"  # no end while paused


async def test_the_minutes_left_as_a_range(hass: HomeAssistant, kitchen, freezer) -> None:
    """WashData jumps back and forth: lower is taken, the low end counts down, higher shows a range,
    and WashData's value comes back after 10 minutes, at 0 or for another program."""
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    shown = []

    async def at(minute_step, minutes, program="Baumwolle 60", state="running"):
        await tick(hass, freezer, minute_step * 60)
        await washdata(hass, state, program=program, remaining=minutes)
        a = hass.states.get(WASHER).attributes
        shown.append((a["remaining_min"], a["remaining_max"]))

    await at(0, 20)
    await at(2, 17)
    await at(2, 19)  # higher: low end 15 – 19
    await at(2, 15)  # low 13, WashData 15: close → one number on the card, both on the sensor
    await at(2, 5)  # lower: taken
    await at(2, 15)  # 3 – 15
    assert shown == [(20, 20), (17, 17), (15, 19), (13, 15), (5, 5), (3, 15)]
    await at(4, 14)  # the low end reached 0: WashData's value again
    assert shown[-1] == (14, 14)
    await at(1, 13)  # lower: 13
    await at(1, 12.5)  # close to the low end (12): not "higher"
    await at(1, 30)  # higher from here …
    await at(9, 29)
    assert shown[-1] == (2, 29)  # … for 9 minutes: still a range
    await at(2, 28)  # 11 minutes higher (and the low end at 0): re-anchored
    assert shown[-1] == (28, 28)
    await at(1, 60, program="Pflegeleicht")  # another program: its value
    assert shown[-1] == (60, 60)
    hass.states.async_set(PROGRAM, "unknown")  # a flicker of the program is no change
    await hass.async_block_till_done()
    await at(1, 75, program="Pflegeleicht")
    assert shown[-1] == (59, 75)
    end = hass.states.get("sensor.kitchen_washer_timer_end").state
    await washdata(hass, "paused")
    await tick(hass, freezer, 1800)
    await washdata(hass, "running")  # after the pause, the end is from now on
    assert hass.states.get("sensor.kitchen_washer_timer_end").state > end
    a = hass.states.get(WASHER).attributes
    assert (a["remaining_min"], a["remaining_max"]) == (59, 75)  # the pause did not count, nor towards the 10 minutes


async def test_the_low_end_stands_while_paused(hass: HomeAssistant, kitchen, freezer) -> None:
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    await washdata(hass, "running", program="Baumwolle 60", remaining=20)
    await washdata(hass, "paused")
    assert hass.states.get(WASHER).attributes["remaining_min_at"] is None
    await tick(hass, freezer, 300)
    await washdata(hass, "running")
    a = hass.states.get(WASHER).attributes
    assert a["remaining_min"] == 20 and a["remaining_min_at"] is not None


async def test_the_first_program_after_detecting_counts(hass: HomeAssistant, kitchen, freezer) -> None:
    device = await washdata_device(hass)
    await add_washdata_station(hass, kitchen, device)
    await washdata(hass, "running", program="detecting...", remaining=90)
    await tick(hass, freezer, 180)
    await washdata(hass, "running", program="Baumwolle 60", remaining=140)
    a = hass.states.get(WASHER).attributes
    assert (a["remaining_min"], a["remaining_max"]) == (140, 140)
