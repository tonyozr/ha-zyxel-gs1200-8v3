from homeassistant.components.number import NumberEntity, NumberMode
from .entity import Base


async def async_setup_entry(hass, entry, async_add_entities):
    c = entry.runtime_data
    items = []
    if c.write_only or {"ingress", "egress"} <= c.data.keys():
        for p in sorted(c.client.allowed):
            for key in ("ingress", "egress"):
                items.append(Limit(entry, key, key.title() + " limit", p))
    if c.client.system and (c.write_only or {"loop", "storm", "pps"} <= c.data.keys()):
        items.append(Limit(entry, "pps", "Storm threshold"))
    async_add_entities(items)


class Limit(Base, NumberEntity):
    _attr_mode = NumberMode.BOX

    def __init__(self, entry, key, label, port=None):
        super().__init__(entry, key, label, port)
        self._attr_native_min_value = 0 if port else 1
        self._attr_native_max_value = 1000000 if port else 500000
        self._attr_native_step = 32 if port else 1
        self._attr_native_unit_of_measurement = "kbit/s" if port else "pps"

    @property
    def native_value(self):
        return self.value

    async def async_set_native_value(self, value):
        await self.set_value(int(value))
