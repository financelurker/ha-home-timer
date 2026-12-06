"""Restore (Undo): a timer stopped, replaced or acknowledged in the last minute comes back as it was."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.home_timer.const import DOMAIN

from .conftest import add_station, tick
from .test_engine import start

HOB = "sensor.kitchen_hob_1"
RICE = "switch.kitchen_hob_1_rice"


async def call(hass, service, **data):
    return await hass.services.async_call(DOMAIN, service, data, blocking=True, return_response=service == "restore")


async def test_a_stopped_timer_goes_on_with_its_time(hass: HomeAssistant, kitchen, freezer) -> None:
    restored = async_capture_events(hass, f"{DOMAIN}_restored")
    timer_id = await start(hass, kitchen.data["area_id"], duration="00:10:00")
    await tick(hass, freezer, 120)
    await call(hass, "cancel", timer_id=timer_id)
    await tick(hass, freezer, 30)  # the pause does not count
    response = await call(hass, "restore", timer_id=timer_id)
    timer = response["timer"]
    assert timer["id"] == timer_id and timer["status"] == "active" and timer["duration"] == 600
    assert timer["remaining"] == 480
    assert restored[0].data["timer_id"] == timer_id
    with pytest.raises(ServiceValidationError):  # once
        await call(hass, "restore", timer_id=timer_id)


async def test_a_replaced_preset_comes_back_with_its_switch(hass: HomeAssistant, kitchen, freezer) -> None:
    await add_station(hass, kitchen, "Hob 1", [("Rice", 600), ("Pasta", 720)])
    cancelled = async_capture_events(hass, f"{DOMAIN}_cancelled")
    await hass.services.async_call("switch", "turn_on", {"entity_id": RICE}, blocking=True)
    rice = hass.states.get(HOB).attributes["timer_id"]
    await tick(hass, freezer, 60)
    await call(hass, "start", entity_id=HOB, preset="Pasta")
    pasta = hass.states.get(HOB).attributes["timer_id"]
    await call(hass, "restore", timer_id=rice)
    await hass.async_block_till_done()
    state = hass.states.get(HOB)
    assert state.attributes["timer_id"] == rice and state.attributes["remaining"] == 540
    assert hass.states.get(RICE).state == "on"
    assert cancelled[-1].data["timer_id"] == pasta and cancelled[-1].data["reason"] == "restored"
    # restoring Pasta now is not possible: it was stopped by the restore, not by someone
    with pytest.raises(ServiceValidationError):
        await call(hass, "restore", timer_id=pasta)


async def test_a_paused_timer_stays_paused(hass: HomeAssistant, kitchen, freezer) -> None:
    timer_id = await start(hass, kitchen.data["area_id"], duration="00:10:00")
    await call(hass, "pause", timer_id=timer_id)
    await call(hass, "cancel", timer_id=timer_id)
    timer = (await call(hass, "restore", timer_id=timer_id))["timer"]
    assert timer["status"] == "paused" and timer["remaining"] == 600


async def test_an_acknowledged_timer_rings_again(hass: HomeAssistant, kitchen, freezer) -> None:
    timer_id = await start(hass, kitchen.data["area_id"], duration="00:01:00")
    await tick(hass, freezer, 61)
    await call(hass, "acknowledge", timer_id=timer_id)
    timer = (await call(hass, "restore", timer_id=timer_id))["timer"]
    assert timer["status"] == "ringing" and timer["overtime"] >= 1


async def test_only_for_a_minute(hass: HomeAssistant, kitchen, freezer) -> None:
    timer_id = await start(hass, kitchen.data["area_id"])
    await call(hass, "cancel", timer_id=timer_id)
    await tick(hass, freezer, 61)
    with pytest.raises(ServiceValidationError):
        await call(hass, "restore", timer_id=timer_id)


async def test_a_station_taken_meanwhile_is_replaced(hass: HomeAssistant, kitchen, freezer) -> None:
    await add_station(hass, kitchen, "Hob 1", [("Rice", 600), ("Pasta", 720)])
    await call(hass, "start", entity_id=HOB, preset="Rice")
    rice = hass.states.get(HOB).attributes["timer_id"]
    await call(hass, "cancel", timer_id=rice)
    await call(hass, "start", entity_id=HOB, preset="Pasta")  # not a replace of Rice: Rice was gone
    pasta = hass.states.get(HOB).attributes["timer_id"]
    await call(hass, "restore", timer_id=rice)
    await hass.async_block_till_done()
    assert hass.states.get(HOB).attributes["timer_id"] == rice
    await call(hass, "restore", timer_id=pasta)  # and back: Pasta was replaced
    await hass.async_block_till_done()
    assert hass.states.get(HOB).attributes["timer_id"] == pasta


async def test_restoring_after_an_assign_keeps_the_moved_timer(hass: HomeAssistant, kitchen, freezer) -> None:
    await add_station(hass, kitchen, "Hob 1", [("Rice", 600)])
    await call(hass, "start", entity_id=HOB, preset="Rice")
    rice = hass.states.get(HOB).attributes["timer_id"]
    dough = await start(hass, kitchen.data["area_id"], name="Dough", duration="00:30:00")
    await hass.services.async_call(DOMAIN, "assign", {"timer_id": dough, "entity_id": HOB}, blocking=True, return_response=True)
    await call(hass, "restore", timer_id=rice)
    await hass.async_block_till_done()
    assert hass.states.get(HOB).attributes["timer_id"] == rice
    await call(hass, "restore", timer_id=dough)  # Dough was replaced by Rice's restore: it can come back too
    await hass.async_block_till_done()
    assert hass.states.get(HOB).attributes["timer_id"] == dough


async def test_an_open_power_timer_only_while_its_run_goes_on(hass: HomeAssistant, kitchen, freezer) -> None:
    from .test_power_station import SENSOR, add_power_station, watts

    hass.states.async_set(SENSOR, "0")
    await add_power_station(hass, kitchen, "Moka pot", "until_off", done={"type": "off"})
    moka = "sensor.kitchen_moka_pot"
    await watts(hass, freezer, 800)
    timer_id = hass.states.get(moka).attributes["timer_id"]
    await call(hass, "cancel", timer_id=timer_id)  # "Don't ring"
    await call(hass, "restore", timer_id=timer_id)  # Undo while it runs: it rings when done again
    await hass.async_block_till_done()
    await watts(hass, freezer, 0, seconds_after=60)
    await tick(hass, freezer, 31)
    assert hass.states.get(moka).state == "ringing"
    await call(hass, "acknowledge", timer_id=timer_id)
    await watts(hass, freezer, 800, seconds_after=5)
    second = hass.states.get(moka).attributes["timer_id"]
    await call(hass, "cancel", timer_id=second)
    await watts(hass, freezer, 0, seconds_after=10)
    await tick(hass, freezer, 31)  # the run is over
    with pytest.raises(ServiceValidationError):
        await call(hass, "restore", timer_id=second)
