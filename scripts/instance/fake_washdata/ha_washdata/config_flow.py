from homeassistant.config_entries import ConfigFlow


class FakeWashDataFlow(ConfigFlow, domain="ha_washdata"):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        return self.async_create_entry(title="Washing machine", data={})
