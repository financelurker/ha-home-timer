"""Take the README screenshots from the local instance (after setup_demo.py and scene.py).

    python shoot.py ../../docs/images            # all
    python shoot.py ../../docs/images panel,phone  # some
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from pathlib import Path

import aiohttp
from playwright.sync_api import Page, sync_playwright

from client import BASE, PASSWORD, USER, Instance, token

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "out")
ONLY = set(sys.argv[2].split(",")) if len(sys.argv) > 2 else None
CHROME = os.environ.get("CHROME")  # a Chrome to use instead of Playwright's Chromium
OUT.mkdir(parents=True, exist_ok=True)
ERRORS: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f" – {detail}"))
    if not ok:
        FAILED.append(name)


async def ids() -> dict:
    async with aiohttp.ClientSession() as s:
        ha = Instance(s, token())
        await ha.connect()
        config = await ha.call({"type": "home_timer/config/get"})
        await ha.close()
    kitchen = next(a for a in config["areas"] if a["name"] == "Kitchen")
    station = {st["name"]: st for st in kitchen["stations"]}
    return {"entry": kitchen["entry_id"], "hob": station["Hob 1"], "moka": station["Moka pot"]}


def login(page: Page) -> None:
    page.goto(BASE + "/")
    page.wait_for_selector("input[name='username']", timeout=60000)
    page.fill("input[name='username']", USER)
    page.fill("input[name='password']", PASSWORD)
    page.keyboard.press("Enter")
    page.wait_for_url(lambda u: "auth" not in u, timeout=60000)
    page.wait_for_timeout(3000)


def go(page: Page, path: str, wait: int = 3500) -> None:
    page.goto(BASE + path)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(wait)


def want(name: str) -> bool:
    return ONLY is None or name in ONLY


def main() -> None:
    ref = asyncio.run(ids())
    with sync_playwright() as p:
        browser = p.chromium.launch(**({"executable_path": CHROME} if CHROME else {}))
        ctx = browser.new_context(viewport={"width": 1366, "height": 860}, device_scale_factor=2, color_scheme="light")
        page = ctx.new_page()
        page.on("pageerror", lambda e: ERRORS.append(f"pageerror: {e}"))
        page.on("console", lambda m: m.type == "error" and "home-timer" in (m.location.get("url") or "") and ERRORS.append(m.text))
        login(page)
        if want("panel"):
            go(page, "/home-timer")
            chips = page.locator("home-timer-panel .stbar .schip")
            names = [chips.nth(i).locator("b").inner_text() for i in range(chips.count()) if chips.nth(i).locator("b").count()]
            stations = names[1:]
            check("the bar lists every station A–Z", stations == sorted(stations, key=str.casefold) and "Moka pot" in stations, names)
            page.screenshot(path=OUT / "panel.png")
            page.locator("home-timer-panel .stbar .schip", has_text="Moka pot").click()
            page.wait_for_timeout(1500)
            check("a station's chip opens it", f"/home-timer/station/{ref['entry']}/{ref['moka']['id']}" in page.url, page.url)
        if want("panel-quick"):
            go(page, "/home-timer/quick")
            check("the quick timers are listed", page.locator("home-timer-panel .preset").count() >= 1)
            page.screenshot(path=OUT / "panel-quick.png")
        if want("panel-ringing"):
            go(page, "/home-timer/ringing")
            cards = page.locator("home-timer-panel .card.area")
            check("one card per area", cards.count() >= 1, cards.count())
            page.locator("home-timer-panel .card.area input.switch").nth(0).click()  # a change shows the save bar and the dot on the tab
            page.wait_for_timeout(500)
            check("a change shows the save bar", page.locator("home-timer-panel .savebar").count() == 1)
            check("… and a dot on its tab", page.locator("home-timer-panel .ntab.on .chg").count() == 1)
            page.locator("home-timer-panel .ntab", has_text=re.compile("Quick", re.I)).click()
            page.wait_for_timeout(500)
            check("the draft stays on the other tab", page.locator("home-timer-panel .savebar").count() == 1 and page.locator("home-timer-panel .dialog").count() == 0)
            page.locator("home-timer-panel .ntab", has_text=re.compile("Ringing", re.I)).click()
            page.wait_for_timeout(500)
            page.screenshot(path=OUT / "panel-ringing.png")
            page.locator("home-timer-panel .savebar button", has_text="Discard").click()
            page.wait_for_timeout(300)
        if want("panel-runs"):
            # the moka pot's page with a draft of its done rule: the live preview on the stored runs
            page.set_viewport_size({"width": 1366, "height": 1500})
            go(page, f"/home-timer/station/{ref['entry']}/{ref['moka']['id']}/runs")
            rows = page.locator("home-timer-panel .runrow")
            check("the page lists the moka pot's runs", rows.count() >= 8, rows.count())
            seeded = rows.filter(has_not_text=re.compile("Today|Running"))
            if seeded.count():
                seeded.first.click()  # a run of seed_runs.py (today's come from scene.py's test runs)
                page.wait_for_timeout(1500)
            check("the page draws the curve", page.locator("home-timer-panel svg.chart path.curve").count() == 1)
            fields = page.locator("home-timer-panel .rgr .sentence input")
            if fields.count() >= 2:
                fields.nth(0).fill("8")  # at least 8 % …
                fields.nth(1).fill("45")  # … within 45 s
                page.wait_for_timeout(2500)
            check("a draft shows its preview", page.locator("home-timer-panel .preview").count() == 1)
            # show a run the draft changes (its dashed ring)
            rows = page.locator("home-timer-panel .runrow").filter(has_not_text=re.compile("Running"))
            for i in range(rows.count()):
                rows.nth(i).click()
                page.wait_for_timeout(700)
                if page.locator("home-timer-panel svg.chart line.mark.dash").count():
                    break
            check("the curve shows the draft's ring", page.locator("home-timer-panel svg.chart line.mark.dash").count() == 1)
            page.locator("home-timer-panel .pane").first.evaluate("el => el.scrollTo(0, 0)")  # the clicks scrolled it
            page.wait_for_timeout(600)
            page.screenshot(path=OUT / "panel-runs.png")
            page.set_viewport_size({"width": 1366, "height": 860})
        if want("panel-learn"):
            # learning: a marked run, and the suggestions from the marked runs
            page.set_viewport_size({"width": 1366, "height": 1900})
            go(page, f"/home-timer/station/{ref['entry']}/{ref['moka']['id']}/runs")
            seeded = page.locator("home-timer-panel .runrow").filter(has_not_text=re.compile("Today|Running"))
            if seeded.count():
                seeded.first.click()
                page.wait_for_timeout(1500)
            check("a marked run shows its mark", page.locator("home-timer-panel svg.chart line.done").count() == 1)
            # a search shows its progress (the bar from the click on) and can be cancelled …
            page.locator("home-timer-panel .sugrow button").first.click()
            try:
                page.wait_for_selector("home-timer-panel .sprog [role=progressbar]", timeout=3000)
                bar = True
            except Exception:  # noqa: BLE001
                bar = False
            check("a search shows its progress bar", bar)
            cancel = page.locator("home-timer-panel .sprog button")
            if cancel.count():
                try:
                    cancel.click(timeout=1000)
                except Exception:  # noqa: BLE001 – it finished meanwhile
                    pass
            page.wait_for_selector("home-timer-panel .sprog", state="detached", timeout=60000)
            cancelled = page.locator("home-timer-panel .suggest .note").filter(has_text="cancelled").count() == 1
            check("Cancel stops the search (or it finished first)", cancelled or page.locator("home-timer-panel .sug").count() > 0)
            # … and the next one runs to its end
            page.locator("home-timer-panel .sugrow button").first.click()
            page.wait_for_selector("home-timer-panel .sug", timeout=60000)
            check("suggestions from the marked runs", page.locator("home-timer-panel .sug").count() >= 2)
            page.wait_for_timeout(800)
            page.screenshot(path=OUT / "panel-learn.png")
            # "Use" a suggestion after picking rules by hand: the rule's select follows it (a select the
            # user touched ignores the options' selected attribute – the bug this guards against)
            select = page.locator("home-timer-panel select.inlsel").first
            saved = select.input_value()
            sugs = page.locator("home-timer-panel .sug")
            target = next((i for i in range(sugs.count()) if sugs.nth(i).get_attribute("data-type") not in (None, saved, "steps")), None)
            if target is None:
                check("Use: a suggestion of another rule to try", False)
            else:
                rule = sugs.nth(target).get_attribute("data-type")
                select.select_option(rule)  # picked by hand once …
                page.wait_for_timeout(400)
                select.select_option("off")  # … then another
                page.wait_for_timeout(400)
                sugs.nth(target).locator("button").click()
                page.wait_for_timeout(600)
                check("Use: the rule's select shows the suggested rule", select.input_value() == rule, (rule, select.input_value()))
                discard = page.locator("home-timer-panel .savebar button").first
                if discard.count():
                    discard.click()
                    page.wait_for_timeout(600)
                check("Discard: the select shows the saved rule again", select.input_value() == saved, (saved, select.input_value()))
            page.set_viewport_size({"width": 1366, "height": 860})
        if want("panel-steps"):
            # steps: add one, move it up, the pins on the curve, remove it again
            page.set_viewport_size({"width": 1366, "height": 1500})
            go(page, f"/home-timer/station/{ref['entry']}/{ref['moka']['id']}/runs")
            seeded = page.locator("home-timer-panel .runrow").filter(has_not_text=re.compile("Today|Running"))
            if seeded.count():
                seeded.first.click()
                page.wait_for_timeout(1500)
            page.locator("home-timer-panel .addstep button").click()
            page.wait_for_timeout(2500)
            steps = page.locator("home-timer-panel .steps.many .step")
            check("+ Add a step: two steps joined by then", steps.count() == 2 and page.locator("home-timer-panel .then").count() == 1, steps.count())
            # for the docs: "it has run for 2 min, then the power falls by …" – the drop only counts once 2 min are past
            steps.nth(1).locator("select.inlsel").select_option("drop")
            page.wait_for_timeout(400)
            steps.nth(0).locator("select.inlsel").select_option("time")
            page.wait_for_timeout(400)
            steps.nth(0).locator(".sentence input").first.fill("120")
            steps.nth(1).locator(".sentence input").last.fill("0")  # its "ignore" counts from step 1: none needed
            page.wait_for_timeout(2500)
            check("steps: the curve pins where each step was met", page.locator("home-timer-panel svg.chart g.pin").count() == 2)
            page.set_viewport_size({"width": 1366, "height": 1640})
            page.locator("home-timer-panel .pane").first.evaluate("el => el.scrollTo(0, 0)")  # the selects scrolled it
            page.wait_for_timeout(600)
            page.screenshot(path=OUT / "panel-steps.png")
            types = [steps.nth(i).locator("select.inlsel").input_value() for i in range(2)]
            steps.nth(1).locator(".tools button").first.click()  # ▲
            page.wait_for_timeout(600)
            moved = [steps.nth(i).locator("select.inlsel").input_value() for i in range(2)]
            check("▲ moves a step up", moved == types[::-1], moved)
            # dragging the handle onto the other step moves it back
            steps.nth(1).locator(".handle").drag_to(steps.nth(0))
            page.wait_for_timeout(600)
            dragged = [steps.nth(i).locator("select.inlsel").input_value() for i in range(2)]
            check("dragging moves a step", dragged == types, dragged)
            check("a sequence offers no \"switches off\"", steps.nth(1).locator("option[value=off]").count() == 0)
            steps.nth(1).locator(".tools button").nth(2).click()  # ×
            page.wait_for_timeout(600)
            check("× removes a step: one rule again", page.locator("home-timer-panel .steps.one .step").count() == 1)
            discard = page.locator("home-timer-panel .savebar button").first
            if discard.count():
                discard.click()
                page.wait_for_timeout(600)
            page.set_viewport_size({"width": 1366, "height": 860})
        if want("reread"):
            # "read again from the history" on a run that is complete: nothing more (and nothing changes)
            go(page, f"/home-timer/station/{ref['entry']}/{ref['moka']['id']}/runs")
            seeded = page.locator("home-timer-panel .runrow").filter(has_not_text=re.compile("Today|Running"))
            if seeded.count():
                seeded.first.click()
                page.wait_for_timeout(1500)
            page.locator("home-timer-panel .runacts button[title*='history']").first.click()
            page.wait_for_selector("home-timer-panel .curve .note, home-timer-panel .curve .err", timeout=20000)
            notes = page.locator("home-timer-panel .curve .note").all_inner_texts()
            check("read again from the history: a seeded run has nothing more", any("nothing more" in n for n in notes), notes)
        if want("zoom"):
            # zoom into the curve: buttons keep the mark in view, the overview moves along, Ctrl + wheel, the whole run again
            page.set_viewport_size({"width": 1366, "height": 1100})
            go(page, f"/home-timer/station/{ref['entry']}/{ref['moka']['id']}/runs")
            seeded = page.locator("home-timer-panel .runrow").filter(has_not_text=re.compile("Today|Running"))
            if seeded.count():
                seeded.first.click()
                page.wait_for_timeout(1500)
            zoom_in = page.locator("home-timer-panel .zoombar button").nth(1)
            for _ in range(3):
                zoom_in.click()
                page.wait_for_timeout(300)
            box = page.locator("home-timer-panel svg.chart").bounding_box()
            done_x = float(page.locator("home-timer-panel svg.chart line.done").get_attribute("x1"))
            check("zoomed in: the overview shows the part", page.locator("home-timer-panel svg.overview rect.ovwin").count() == 1)
            check("zoomed in: the mark stays in view", 52 <= done_x <= box["width"] - 14, done_x)
            widths = page.locator("home-timer-panel svg.chart rect").evaluate_all("els => els.map((e) => +e.getAttribute('width'))")
            check("zoomed in: no shape of negative width", all(w >= 0 for w in widths), widths)
            page.screenshot(path=OUT / "zoom.png")
            # the power scale fits the part shown – the toggle gives the whole range back
            top_label = lambda: float(page.locator("home-timer-panel svg.chart text.ax.y").last.text_content().split()[0])  # noqa: E731
            fitted = top_label()
            page.locator("home-timer-panel .zoombar button[aria-pressed]").click()
            page.wait_for_timeout(300)
            full = top_label()
            page.locator("home-timer-panel .zoombar button[aria-pressed]").click()
            page.wait_for_timeout(300)
            check("zoomed in: the power scale fits the part shown", fitted < full and top_label() == fitted, (fitted, full))
            label = page.locator("home-timer-panel .zoombar .chs").inner_text()
            # zoomed in, a click sets the mark where it is in the view (to the second)
            secs = lambda txt: sum(int(x) * 60 ** i for i, x in enumerate(reversed(txt.strip().split(":"))))  # noqa: E731
            a, b = (secs(x) for x in label.split("–"))
            page.mouse.click(box["x"] + 52 + (box["width"] - 66) / 2, box["y"] + box["height"] / 2)
            page.wait_for_timeout(500)
            placed = secs(page.locator("home-timer-panel .mbar b").inner_text().split()[-1])
            check("zoomed in: a click sets the mark there", abs(placed - (a + b) / 2) <= 2, (placed, a, b))
            ov = page.locator("home-timer-panel svg.overview").bounding_box()
            page.mouse.click(ov["x"] + ov["width"] * 0.2, ov["y"] + ov["height"] / 2)  # move to the first fifth
            page.wait_for_timeout(400)
            check("the overview moves the part shown", page.locator("home-timer-panel .zoombar .chs").inner_text() != label)
            # its edges are grips: dragging the right one makes the part shown wider
            a1, b1 = (secs(x) for x in page.locator("home-timer-panel .zoombar .chs").inner_text().split("–"))
            grip = page.locator("home-timer-panel svg.overview rect.ovgrip").nth(1).bounding_box()
            page.mouse.move(grip["x"] + 3, grip["y"] + 9)
            page.mouse.down()
            page.mouse.move(grip["x"] + 3 + ov["width"] * 0.15, grip["y"] + 9, steps=6)
            page.mouse.up()
            page.wait_for_timeout(400)
            a2, b2 = (secs(x) for x in page.locator("home-timer-panel .zoombar .chs").inner_text().split("–"))
            check("dragging the window's edge makes the part shown wider", abs(a2 - a1) <= 1 and b2 > b1 + 30, (a1, b1, a2, b2))
            page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            page.keyboard.down("Control")
            page.mouse.wheel(0, 400)  # out
            page.keyboard.up("Control")
            page.wait_for_timeout(400)
            page.locator("home-timer-panel .zoombar button[aria-label='The whole run']").click()
            page.wait_for_timeout(400)
            check("the whole run again: no overview", page.locator("home-timer-panel svg.overview").count() == 0)
            page.set_viewport_size({"width": 1366, "height": 860})
        if want("panel-station"):
            go(page, f"/home-timer/station/{ref['entry']}/{ref['hob']['id']}/presets")
            check("a station by hand has its presets on a tab", page.locator("home-timer-panel .preset").count() >= 1)
            page.screenshot(path=OUT / "panel-station.png")
            go(page, f"/home-timer/station/{ref['entry']}/{ref['hob']['id']}")
            check("… and its start buttons on the overview", page.locator("home-timer-panel .qt .q").count() >= 1)
            page.screenshot(path=OUT / "panel-station-overview.png")
        if want("panel-power"):
            go(page, f"/home-timer/station/{ref['entry']}/{ref['moka']['id']}")
            check("the power station's overview lists its last runs", page.locator("home-timer-panel .runrow.mini").count() >= 1)
            page.screenshot(path=OUT / "panel-power-overview.png")
            go(page, f"/home-timer/station/{ref['entry']}/{ref['moka']['id']}/settings")
            check("its settings: what the timer does, on and off", page.locator("home-timer-panel .opts").count() == 1 and page.locator("home-timer-panel .ruleline").count() == 1)
            page.locator("home-timer-panel .ident input").first.fill("Moka pot 2")
            page.wait_for_timeout(400)
            check("a change marks the settings tab", page.locator("home-timer-panel .ntab.on .chg").count() == 1)
            page.locator("home-timer-panel .ntab", has_text=re.compile("Runs", re.I)).click()
            page.wait_for_timeout(800)
            check("the draft stays on the runs tab", page.locator("home-timer-panel .savebar").count() == 1 and page.locator("home-timer-panel .dialog").count() == 0)
            page.screenshot(path=OUT / "panel-power-settings.png")
            page.locator("home-timer-panel .savebar button", has_text="Discard").click()
            page.wait_for_timeout(300)
        if want("dashboard"):
            go(page, "/dashboard-timers/kitchen", 5000)
            page.screenshot(path=OUT / "dashboard.png")
        if want("cards"):
            page.set_viewport_size({"width": 1366, "height": 1000})  # the area card's last row too
            go(page, "/dashboard-timers/cards", 5000)
            check("the cards are defined", page.evaluate("!!customElements.get('home-timer-station-card') && !!customElements.get('home-timer-area-card')"))
            page.screenshot(path=OUT / "cards.png")
            # Overview Plus device rules: the station card with the area's device shows the area card
            check("an area's device gets the area card", page.evaluate("""() => {
                const hass = document.querySelector('home-assistant').hass;
                const el = document.createElement('home-timer-station-card');
                el.setConfig({type: 'custom:home-timer-station-card', device: hass.entities['sensor.kitchen_home_timer_timers'].device_id});
                el.hass = hass;
                document.body.appendChild(el);
                return new Promise((ok) => setTimeout(() => { const r = !!el.shadowRoot.querySelector('home-timer-area-card'); el.remove(); ok(r); }, 1500));
            }"""))
            hob = page.locator("home-timer-station-card").nth(0)
            area = page.locator("home-timer-area-card")
            hass_js = "document.querySelector('home-assistant').hass"
            rice_id = page.evaluate(f"{hass_js}.states['sensor.kitchen_hob_1'].attributes.timer_id")
            # stop with Undo
            hob.locator("button[aria-label='Stop']").click()
            page.wait_for_timeout(1500)
            check("stopping offers Undo", hob.locator(".toast .undo").count() == 1)
            page.screenshot(path=OUT / "cards-stopped.png")
            hob.locator(".toast .undo").click()
            page.wait_for_timeout(1500)
            check("Undo brings the same timer back", page.evaluate(f"{hass_js}.states['sensor.kitchen_hob_1'].attributes.timer_id") == rice_id)
            check("Undo keeps its switch on", page.evaluate(f"{hass_js}.states['switch.kitchen_hob_1_rice'].state") == "on")
            # Custom on the area: +5, +1, +1 = 7 min
            area.locator("button.ghost").click()
            for label in ("+5 min", "+1 min", "+1 min"):
                area.locator("button.k", has_text=label).first.click()
            page.wait_for_timeout(300)
            check("Custom composes 7:00", "7:00" in area.locator(".dial").inner_text())
            page.screenshot(path=OUT / "cards-compose.png")
            area.locator("button.go").click()
            page.wait_for_timeout(1500)
            check("Custom started a timer", area.locator("button.r", has_text="Custom timer").count() >= 1)
            # Start at 0:00 shows a hint
            area.locator("button.ghost").click()
            area.locator("button.go").click()
            page.wait_for_timeout(300)
            check("Start at 0:00 asks for time", area.locator(".err").count() == 1)
            area.locator("button.k", has_text="Cancel").click()
            page.wait_for_timeout(1500)
            page.screenshot(path=OUT / "cards-after.png")
            # a hob rings: snooze, then stop
            page.evaluate("document.querySelector('home-assistant').hass.callService('home_timer', 'start', {name: 'Eggs', duration: '0:00:03'}, {entity_id: 'sensor.kitchen_hob_2'})")
            page.wait_for_timeout(6000)
            hob2 = page.locator("home-timer-station-card").nth(1)
            check("a ringing hob offers ring again later", hob2.locator("button.k", has_text="ring again later").count() == 1)
            page.screenshot(path=OUT / "cards-ringing.png")
            hob2.locator("button.k", has_text="ring again later").click()
            page.wait_for_timeout(1500)
            check("snoozed after +1 min", "Snoozed" in hob2.locator(".st").inner_text())
            page.screenshot(path=OUT / "cards-snoozed.png")
            hob2.locator("button[aria-label='Stop']").click()
            page.wait_for_timeout(1500)
            check("the hob is ready again", "Ready" in hob2.locator(".st").inner_text())
            # a ringing timer stopped by mistake rings again with Undo
            page.evaluate(f"{hass_js}.callService('home_timer', 'start', {{name: 'Eggs', duration: '0:00:02'}}, {{entity_id: 'sensor.kitchen_hob_2'}})")
            page.wait_for_timeout(5000)
            hob2.locator("button.stop").click()
            page.wait_for_timeout(1500)
            hob2.locator(".toast .undo").click()
            page.wait_for_timeout(1500)
            check("Undo after Stop rings again", "Ringing" in hob2.locator(".st").inner_text())
            hob2.locator("button.stop").click()
            page.wait_for_timeout(1000)
            page.screenshot(path=OUT / "cards-ready.png")
            page.set_viewport_size({"width": 390, "height": 1600})
            go(page, "/dashboard-timers/cards", 4000)
            page.screenshot(path=OUT / "cards-phone.png", full_page=True)
            page.set_viewport_size({"width": 1366, "height": 860})
        if want("washdata"):
            # a washer following WashData (the test double; python washdata.py first)
            hass_js = "document.querySelector('home-assistant').hass"
            wd = lambda **v: page.evaluate(f"{hass_js}.callService('ha_washdata', 'set', {json.dumps(v)})")
            wd(washer_state="off", washer_program="off", current_phase=None, time_remaining=None, total_duration=None, cycle_progress=None, current_power=0)
            page.set_viewport_size({"width": 1366, "height": 700})
            go(page, "/dashboard-timers/laundry", 4000)
            card = page.locator("home-timer-station-card").first
            shots = []

            def step(name, wait=1500, **values):
                if values:
                    wd(**values)
                page.wait_for_timeout(wait)
                card.screenshot(path=OUT / f"wd-{name}.png")
                shots.append(name)
                return card.locator(".st").inner_text()

            check("off", "Off" in step("off"))
            check("started: running, detecting", "Running" in step("started", washer_state="running", washer_program="detecting...", current_power=2150)
                  and "detecting" in card.locator(".sub").inner_text())
            step("running", washer_state="running", washer_program="Cotton 60", current_phase="Rinse", time_remaining=72,
                 total_duration=134, cycle_progress=46, current_power=410)
            check("WashData's time left, big, as an estimate", card.locator(".big").inner_text().strip() == "~1:12 h")
            check("phase labels from WashData", card.locator(".phases span").count() == 3 and card.locator(".phases span.on").inner_text() == "Rinse")
            step("lower", time_remaining=60)
            step("range", time_remaining=70)
            check("WashData jumping higher shows a range", card.locator(".big").inner_text().strip() == "~1:00–1:10 h")
            card.screenshot(path=OUT / "wd-range.png")
            check("paused at the machine", "Paused" in step("paused", washer_state="user_paused"))
            step("running2", washer_state="running")
            check("done rings", "Ringing" in step("done", wait=2500, washer_state="finished", time_remaining=0, cycle_progress=100))
            card.locator("button.stop").click()
            check("stopped: Undo", "Undo" in step("stopped") or card.locator(".toast .undo").count() == 1)
            wd(washer_state="idle", washer_program="off", current_phase=None)
            page.wait_for_timeout(1500)
            check("off with the last cycle", "Cotton 60" in card.locator(".sub").inner_text())
            step("off-after", wait=6000)
            # the panel: the station's settings and overview
            wd_ids = page.evaluate(f"{hass_js}.callWS({{type: 'home_timer/config/get'}}).then((c) => {{ const a = c.areas.find((x) => x.name === 'Bathroom'); return [a.entry_id, a.stations.find((s) => s.name === 'Washer').id]; }})")
            page.set_viewport_size({"width": 1366, "height": 1000})
            go(page, f"/home-timer/station/{wd_ids[0]}/{wd_ids[1]}/settings", 4000)
            check("the panel lists what it reads", page.locator("home-timer-panel table.wdreads tr").count() == 7)
            page.screenshot(path=OUT / "panel-washdata.png")
            go(page, f"/home-timer/station/{wd_ids[0]}/{wd_ids[1]}/overview", 3000)
            page.screenshot(path=OUT / "panel-washdata-overview.png")
            page.set_viewport_size({"width": 1366, "height": 860})
        if want("device"):
            go(page, f"/config/devices/device/{ref['hob']['device_id']}", 4000)
            page.screenshot(path=OUT / "device.png")
        if want("checks"):
            # the ways into the panel, in the real frontend
            go(page, "/config/integrations/integration/home_timer", 4000)
            page.locator(f"ha-config-entry-row[data-entry-id='{ref['entry']}'] ha-icon-button.link, "
                         f"ha-icon-button[href*='config_entry={ref['entry']}']").first.click()
            page.wait_for_timeout(3000)
            check("cog of an area opens the panel", "/home-timer" in page.url and ref["entry"] in page.url, page.url)
            focus = page.locator("home-timer-panel .card.area.focus")
            check("panel shows the area's card", focus.count() == 1 and "Kitchen" in focus.inner_text(), page.url)
            go(page, f"/config/devices/device/{ref['hob']['device_id']}", 4000)
            link = page.locator("a[href*='/home-timer/station/']").first
            check("device page links to the station", link.count() > 0, page.url)
            if link.count():
                link.click()
                page.wait_for_timeout(3000)
                check("the link opens the station", f"/home-timer/station/{ref['entry']}/{ref['hob']['id']}" in page.url, page.url)
        if want("phone"):
            phone = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=3, is_mobile=True, has_touch=True)
            pp = phone.new_page()
            login(pp)
            go(pp, "/home-timer")
            pp.screenshot(path=OUT / "phone-area.png")
            go(pp, f"/home-timer/station/{ref['entry']}/{ref['moka']['id']}/runs")
            pp.screenshot(path=OUT / "phone-power.png")
            pp.locator("home-timer-panel .runrow").first.scroll_into_view_if_needed()  # down to the runs
            pp.mouse.move(195, 600)
            pp.mouse.wheel(0, -260)  # … with the end of what the timer should do above them
            pp.wait_for_timeout(800)
            pp.screenshot(path=OUT / "phone-runs.png")
        browser.close()
    check("no errors of the panel in the browser", not ERRORS, ERRORS)
    sys.exit(1 if FAILED else 0)


main()
