from homeassistant.components.select import SelectEntity
from homeassistant.exceptions import HomeAssistantError
from .api import SPEED, matches
from .entity import Base

DEVICE = "Device selects VLAN"
CUSTOM = "Custom configuration"


async def async_setup_entry(hass, entry, async_add_entities):
    c = entry.runtime_data
    items = [Choice(entry, k, label, p) for p in sorted(c.client.allowed)
             for k, label in [("profile", "VLAN"), ("speed", "Speed")]]
    if c.client.system and (c.write_only or "router" in c.data):
        items.append(Choice(entry, "router", "IGMP router port"))
    async_add_entities(items)


class Choice(Base, SelectEntity):
    @property
    def options(self):
        if self.key == "speed":
            return SPEED
        if self.key == "router":
            return ["Auto"] + list(map(str, range(1, 9)))
        c = self.coordinator
        ids = set(c.data.get("vlans", {1, c.native, *c.tags}))
        opts = [f"VLAN {v}" for v in sorted(ids)]
        if c.tags and {c.native, *c.tags} <= ids:
            opts.insert(0, DEVICE)
        if self.current_option == CUSTOM:
            opts.append(CUSTOM)
        return opts

    @property
    def current_option(self):
        if self.key == "speed":
            return SPEED[self.value] if self.value is not None else None
        if self.key == "router":
            return {0: "Auto", **{1 << i: str(i+1) for i in range(8)}}.get(self.value)
        c = self.coordinator
        if "pvid" not in c.data:
            return None
        native = c.data["pvid"][self.port]
        if matches(c.data, self.port, native, set()):
            return f"VLAN {native}"
        if c.tags and matches(c.data, self.port, c.native, c.tags):
            return DEVICE
        return CUSTOM

    async def async_select_option(self, option):
        if option not in self.options or option == CUSTOM:
            raise HomeAssistantError("Choose a configured profile")
        if self.key == "speed":
            await self.set_value(SPEED.index(option))
        elif self.key == "router":
            await self.set_value(0 if option == "Auto" else 1 << (int(option)-1))
        elif option == DEVICE:
            await self.set_value((self.coordinator.native, self.coordinator.tags))
        else:
            await self.set_value((int(option.split()[1]), set()))
