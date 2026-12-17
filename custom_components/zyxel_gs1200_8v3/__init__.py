"""Home Assistant integration for Zyxel GS1200-8v3."""
from homeassistant.config_entries import ConfigEntryState
import asyncio
from datetime import timedelta

from aiohttp import ClientError
import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.service import async_register_admin_service
import logging

from .api import Client, Error, explain, tls

DOMAIN = "zyxel_gs1200_8v3"
PLATFORMS = ["sensor", "switch", "select", "number"]
ERRORS = (Error, ClientError, TimeoutError, ValueError, KeyError, OSError)
VID = vol.All(vol.Coerce(int), vol.Range(min=1, max=4094))
PORT = vol.All(vol.Coerce(int), vol.Range(min=1, max=8))


class Coordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry, context):
        super().__init__(hass, logging.getLogger(__name__), name=DOMAIN,
                         config_entry=entry, update_interval=timedelta(seconds=90))
        self.cfg = {**entry.data, **entry.options}
        self.client = Client(self.cfg, context)
        self.lock = asyncio.Lock()
        self.native = int(self.cfg.get("native", 1))
        self.tags = {int(i) for i in self.cfg.get("tags", "").split(",") if i.strip()}

    async def _async_update_data(self):
        try:
            async with self.lock, self.client.session():
                return await self.client.read()
        except ERRORS as exc:
            raise UpdateFailed(explain(exc, self.client.stage)) from exc

    async def write(self, key, value, port=None):
        async with self.lock:
            try:
                async with self.client.session():
                    current = await self.client.read()
                    data = await self.client.change(current, key, value, port)
                self.async_set_updated_data(data)
            except ERRORS as exc:
                detail = explain(exc, self.client.stage)
                self.async_set_update_error(UpdateFailed(detail))
                raise HomeAssistantError(f"{detail}. Verify port and VLAN state before retrying.") from exc


async def async_setup(hass, config):
    async def handle(call):
        args = call.data
        entry = hass.config_entries.async_get_entry(args["entry_id"])
        if not entry or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
            raise HomeAssistantError("Select a loaded Zyxel GS1200-8v3 entry")
        c = entry.runtime_data
        if call.service == "set_profile":
            await c.write("profile", (args["vlan"], set(args["tagged"])), args["port"])
        else:
            await c.write(call.service.split("_")[0], args["vlan"], args.get("port"))

    for name in ("set_profile", "create_vlan", "delete_vlan"):
        schema = {vol.Required("entry_id"): str, vol.Required("vlan"): VID}
        if name != "delete_vlan":
            schema[vol.Required("port")] = PORT
        if name == "set_profile":
            schema[vol.Optional("tagged", default=list)] = [VID]
        async_register_admin_service(hass, DOMAIN, name, handle, vol.Schema(schema))
    return True


async def async_setup_entry(hass, entry):
    ctx = await hass.async_add_executor_job(tls, entry.data["verify"])
    entry.runtime_data = Coordinator(hass, entry, ctx)
    await entry.runtime_data.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(reload_entry))
    return True


async def reload_entry(hass, entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass, entry):
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
