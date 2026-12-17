from homeassistant.components.sensor import SensorEntity
from .api import PORTS
from .entity import Base


async def async_setup_entry(hass, entry, async_add_entities):
    items = [Operation(entry, "operation", "Current operation"),
             Reading(entry, "vlans", "VLAN count"), Reading(entry, "management", "Management VLAN")]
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

class Operation(Base, SensorEntity):
    """Report local activity independently of the last network result."""

    @property
    def available(self):
        return True

    @property
    def icon(self):
        return "mdi:timer-sand" if self.coordinator.operations else "mdi:lan"

    @property
    def native_value(self):
        active = next(iter(self.coordinator.operations.values()), None)
        if active is None:
            return "Idle"
        key, port, value = active
        if key == "refresh":
            return "Refreshing switch"
        if key == "profile":
            return f"Port {port} · Applying VLAN {value[0]} profile"
        if key in ("create", "delete"):
            action = "Creating" if key == "create" else "Deleting"
            return f"{action} VLAN {value}"
        label = {
            "enabled": "Ethernet", "flow": "flow control", "speed": "speed",
            "ingress": "ingress limit", "egress": "egress limit",
            "led": "panel LEDs", "eee": "EEE", "igmp": "IGMP snooping",
            "router": "IGMP router port", "drop": "multicast filtering",
            "loop": "loop prevention", "storm": "storm control", "pps": "storm threshold",
        }.get(key, key)
        prefix = f"Port {port} · " if port else ""
        return f"{prefix}Updating {label}"

    @property
    def extra_state_attributes(self):
        operations = self.coordinator.operations
        active = next(iter(operations.values()), None)
        if active is None:
            return {"busy": False, "queued": 0}
        key, port, value = active
        attrs = {"busy": True, "queued": len(operations) - 1, "operation": key, "port": port}
        if key == "profile":
            attrs.update(native_vlan=value[0], tagged=sorted(value[1]))
        elif value is not None:
            attrs["target"] = value
        return attrs
