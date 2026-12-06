"""A stand-in for WashData on the screenshot instance: the same unique ids and translation keys,
states set by the action ha_washdata.set, phases as the program sensor's phase_ranges. Not shipped."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.dispatcher import async_dispatcher_send

DOMAIN = "ha_washdata"
SIGNAL = "ha_washdata_fake_update"
PHASES = {
    "Cotton 60": [
        {"name": "Wash", "start": 0, "end": 70, "description": ""},
        {"name": "Rinse", "start": 70, "end": 115, "description": ""},
        {"name": "Spin", "start": 115, "end": 134, "description": ""},
    ]
}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {"washer_state": "off"}

    async def set_values(call: ServiceCall) -> None:
        for values in hass.data[DOMAIN].values():
            values.update({k: v for k, v in call.data.items()})
        async_dispatcher_send(hass, SIGNAL)

    if not hass.services.has_service(DOMAIN, "set"):
        hass.services.async_register(DOMAIN, "set", set_values, vol.Schema({}, extra=vol.ALLOW_EXTRA))
    await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, ["sensor"])
