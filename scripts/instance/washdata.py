"""A washer that follows WashData (B19) on the screenshot instance, with the WashData test double
(fake_washdata/, linked into config/custom_components/ha_washdata).

    python washdata.py          # adds the double's entry and the station "Washer" in the bathroom, once
"""

import asyncio

import aiohttp

from client import Instance, token


async def main() -> None:
    async with aiohttp.ClientSession() as s:
        ha = Instance(s, token())
        await ha.connect()
        entries = await ha.call({"type": "config_entries/get"})
        if not any(e["domain"] == "ha_washdata" for e in entries):
            await ha.rest("POST", "/api/config/config_entries/flow", {"handler": "ha_washdata"})
            await asyncio.sleep(3)
        devices = await ha.call({"type": "config/device_registry/list"})
        washer = next(d for d in devices if d.get("manufacturer") == "WashData")
        bathroom = next(e for e in await ha.call({"type": "config_entries/get"}) if e["domain"] == "home_timer" and e["title"] == "Bathroom")
        config = await ha.call({"type": "home_timer/config/get"})
        area = next(a for a in config["areas"] if a["entry_id"] == bathroom["entry_id"])
        if not any(st["name"] == "Washer" for st in area["stations"]):
            result = await ha.call({"type": "home_timer/station/save", "entry_id": bathroom["entry_id"], "station_id": None, "version": None,
                                    "station": {"name": "Washer", "icon": "", "mode": "washdata", "presets": [],
                                                "washdata": {"device": washer["id"], "on_done": "ring"}}})
            assert result.get("saved"), result
        await ha.service("ha_washdata", "set", {"washer_state": "off", "washer_program": None, "current_phase": None,
                                                 "time_remaining": None, "total_duration": None, "cycle_progress": None, "current_power": 0})
        print("washer ready")
        await ha.close()


asyncio.run(main())
