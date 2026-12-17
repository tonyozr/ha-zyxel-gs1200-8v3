from homeassistant.helpers.update_coordinator import CoordinatorEntity
from . import DOMAIN
from .api import members


class Base(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, entry, key, label, port=None):
        super().__init__(entry.runtime_data)
        self.key = key
        self.port = port
        self._attr_unique_id = f"{entry.entry_id}_{key}_{port or 0}"
        self._attr_name = f"Port {port} {label}" if port else label
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry.entry_id)}, "manufacturer": "Zyxel",
            "model": "GS1200-8v3", "name": entry.title,
            "configuration_url": self.coordinator.client.base,
            "sw_version": self.coordinator.data["identity"].get("firmwareStr"),
        }

    @property
    def icon(self):
        progress = self.coordinator.progress(self.key, self.port)
        if progress == "running":
            return "mdi:timer-sand"
        if progress == "queued":
            return "mdi:clock-outline"
        return super().icon

    @property
    def value(self):
        v = self.coordinator.data.get(self.key)
        return v.get(self.port) if self.port and v is not None else v

    @property
    def extra_state_attributes(self):
        d = self.coordinator.data
        field = "pvid" if self.key == "profile" else self.key
        attrs = {"last_observed": self.coordinator.observations.get(field)}
        if progress := self.coordinator.progress(self.key, self.port):
            attrs["operation_status"] = progress
        if self.key in ("pvid", "profile") and "pvid" in d:
            return {**attrs, "tagged": members(d, self.port, 2), "untagged": members(d, self.port, 3),
                    "pvid": d["pvid"][self.port], "admin_enabled": d.get("enabled", {}).get(self.port) == 1 if "enabled" in d else None}
        return attrs or None

    async def set_value(self, value):
        await self.coordinator.write(self.key, value, self.port)
