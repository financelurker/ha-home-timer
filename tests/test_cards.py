"""The dashboard cards: what they read from the entities, their texts, and how they are loaded."""

from __future__ import annotations

import json
import re
from unittest.mock import patch

from homeassistant.core import HomeAssistant

from custom_components.home_timer.panel import CARDS, FRONTEND

from .conftest import add_station, tick
from .test_power_station import SENSOR, add_power_station, engine_of, watts
from .test_quick_switches import quick


def test_card_texts_complete() -> None:
    """Every text the cards use exists in en and de (the editors' labels are built from field names)."""
    en = json.loads((FRONTEND / "i18n/en.json").read_text(encoding="utf-8"))
    de = json.loads((FRONTEND / "i18n/de.json").read_text(encoding="utf-8"))
    source = (FRONTEND / CARDS).read_text(encoding="utf-8")
    used = {f"card.{k}" for k in re.findall(r'\bt\("([a-z_]+)"', source)}
    used |= {f"card.editor_{n}" for n in ("entity", "area", "name", "sound")}
    assert used and sorted(used - set(en)) == [] and sorted(used - set(de)) == []


async def test_the_cards_are_loaded_on_every_dashboard(hass: HomeAssistant) -> None:
    from custom_components.home_timer.panel import async_setup_panel

    hass.config.components.add("frontend")
    with (
        patch.object(hass, "http") as http,
        patch("homeassistant.components.frontend.async_register_built_in_panel"),
        patch("homeassistant.components.frontend.add_extra_js_url") as extra,
    ):
        http.async_register_static_paths = _async_none
        await async_setup_panel(hass)
    assert extra.call_args.args[1].endswith(f"/{CARDS}")


async def _async_none(*_args, **_kwargs) -> None:
    return None


async def test_what_the_cards_read(hass: HomeAssistant, kitchen) -> None:
    await quick(hass, kitchen, ("Tea", 60), ("Eggs", 420))
    await add_station(hass, kitchen, "Hob 1", [("Rice", 600)])
    assert hass.states.get("sensor.kitchen_home_timer_timers").attributes["quick_timers"] == ["Tea", "Eggs"]
    hob = hass.states.get("sensor.kitchen_hob_1").attributes
    assert hob["manual_controls"] is True and hob["presets"] == ["Rice"]


async def test_what_the_power_card_reads(hass: HomeAssistant, kitchen, freezer) -> None:
    hass.states.async_set(SENSOR, "0")
    station = await add_power_station(hass, kitchen, "Moka pot", "until_off", done={"type": "off"})
    attrs = hass.states.get("sensor.kitchen_moka_pot").attributes
    assert attrs["manual_controls"] is False
    assert attrs["usual_duration"] is None and attrs["last_run"] is None
    assert attrs["marked_runs"] == 0 and attrs["learning"] is True and attrs["marked_now"] is False
    await watts(hass, freezer, 800)
    await tick(hass, freezer, 60)
    await hass.services.async_call("button", "press", {"entity_id": "button.kitchen_moka_pot_done_now"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.kitchen_moka_pot").attributes["marked_now"] is True
    await watts(hass, freezer, 0, seconds_after=60)
    await tick(hass, freezer, 31)
    attrs = hass.states.get("sensor.kitchen_moka_pot").attributes
    assert attrs["marked_runs"] == 1 and attrs["learning"] is True and attrs["marked_now"] is False
    assert attrs["usual_duration"] is not None and attrs["last_run"] is not None
    # leaving the run out (panel) takes it from the count
    engine = engine_of(kitchen)
    run = engine.runs.list(station)[-1]
    engine.runs.set_skip(station, run["id"], True)
    engine.notify_power()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.kitchen_moka_pot").attributes["marked_runs"] == 0
