"""One-shot update of the entire switch."""
from homeassistant.components.button import ButtonEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo

from . import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([RefreshButton(entry)])


class RefreshButton(ButtonEntity):
    """Remain available after a failed read so the user can retry."""

    _attr_has_entity_name = True
    _attr_name = "Refresh now"
    _attr_icon = "mdi:refresh"
    _attr_should_poll = False

    def __init__(self, entry):
        self.coordinator = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}_refresh"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})

    async def async_press(self):
        await self.coordinator.async_refresh()
        if not self.coordinator.last_update_success:
            reason = self.coordinator.last_exception or "No response from switch"
            raise HomeAssistantError(f"Switch refresh failed: {reason}")
