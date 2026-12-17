from homeassistant.components.sensor import SensorEntity
from .api import PORTS
from .entity import Base


async def async_setup_entry(hass, entry, async_add_entities):
    items = [Reading(entry, "vlans", "VLAN count"), Reading(entry, "management", "Management VLAN")]
    for p in PORTS:
        items.append(Reading(entry, "pvid", "PVID", p))
        items.append(Reading(entry, "link", "Link", p))
    async_add_entities(items)


class Reading(Base, SensorEntity):
    @property
    def native_value(self):
        return len(self.value) if self.key == "vlans" and self.value is not None else self.value

    @property
    def native_unit_of_measurement(self):
        return "Mbit/s" if self.key == "link" else None

    @property
    def extra_state_attributes(self):
        if self.key == "vlans" and self.value is not None:
            return {**(super().extra_state_attributes or {}), "ids": sorted(self.value), "enabled": self.coordinator.data["vlan_enabled"]}
        return super().extra_state_attributes
