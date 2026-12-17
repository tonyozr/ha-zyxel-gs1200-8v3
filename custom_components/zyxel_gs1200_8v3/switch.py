from homeassistant.components.switch import SwitchEntity
from .entity import Base


async def async_setup_entry(hass, entry, async_add_entities):
    c = entry.runtime_data
    items = [Toggle(entry, k, label, p) for p in sorted(c.client.allowed)
             for k, label in [("enabled", "Ethernet"), ("flow", "Flow control")]]
    if c.client.system:
        for k, label in [("led", "Panel LEDs"), ("eee", "Energy efficient Ethernet"),
                         ("igmp", "IGMP snooping"), ("drop", "Drop unknown multicast"),
                         ("loop", "Loop prevention"), ("storm", "Storm control")]:
            if c.write_only or k in c.data and (k not in ("loop", "storm") or {"loop","storm","pps"} <= c.data.keys()):
                items.append(Toggle(entry, k, label))
    async_add_entities(items)


class Toggle(Base, SwitchEntity):
    @property
    def is_on(self):
        return bool(self.value) if self.value is not None else None

    async def async_turn_on(self, **kwargs):
        await self.set_value(1)

    async def async_turn_off(self, **kwargs):
        await self.set_value(0)
