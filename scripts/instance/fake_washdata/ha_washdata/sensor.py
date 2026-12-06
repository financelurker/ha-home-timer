from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from . import DOMAIN, SIGNAL

KEYS = {"washer_state": None, "washer_program": None, "time_remaining": "min", "total_duration": "min",
        "cycle_progress": "%", "current_phase": None, "current_power": "W"}


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(FakeSensor(hass, entry, key, unit) for key, unit in KEYS.items())


class FakeSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hass, entry, key, unit):
        self._values = hass.data[DOMAIN][entry.entry_id]
        self._key = key
        self._attr_translation_key = key
        self._attr_name = key.replace("_", " ").capitalize()
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_native_unit_of_measurement = unit
        self._attr_device_info = {"identifiers": {(DOMAIN, entry.entry_id)}, "name": entry.title, "manufacturer": "WashData"}

    async def async_added_to_hass(self):
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self.async_write_ha_state))

    @property
    def native_value(self):
        return self._values.get(self._key)

    @property
    def extra_state_attributes(self):
        from . import PHASES

        if self._key != "washer_program":
            return None
        return {"phase_ranges": PHASES.get(self._values.get("washer_program"), [])}
