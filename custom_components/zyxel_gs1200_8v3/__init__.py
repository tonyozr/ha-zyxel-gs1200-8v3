"""Home Assistant integration for Zyxel GS1200-8v3."""
from homeassistant.config_entries import ConfigEntryState
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from homeassistant.helpers.storage import Store

from aiohttp import ClientError
import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.service import async_register_admin_service
import logging

from .api import Client, Error, explain, tls

DOMAIN = "zyxel_gs1200_8v3"
PLATFORMS = ["sensor", "switch", "select", "number", "button"]
ERRORS = (Error, ClientError, TimeoutError, ValueError, KeyError, OSError)
VID = vol.All(vol.Coerce(int), vol.Range(min=1, max=4094))
PORT = vol.All(vol.Coerce(int), vol.Range(min=1, max=8))


def snapshot_store(hass, entry):
    return Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")


def restore(snapshot):
    """JSON keys are strings. Restore port and VLAN numbers for the API."""
    if not snapshot:
        return {"identity": {}}
    data = snapshot["data"]
    for key in ("vlans", "pvid", "link", "enabled", "flow", "speed", "ingress", "egress"):
        if key in data:
            data[key] = {int(i): v for i, v in data[key].items()}
    return data


class Coordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry, context):
        self.periodic = entry.options.get("update_periodically", False)
        self.store = snapshot_store(hass, entry)
        self.observed_at = None
        self.observations = {}
        super().__init__(hass, logging.getLogger(__name__), name=DOMAIN,
                         config_entry=entry, update_interval=timedelta(seconds=90) if self.periodic else None)
        self.cfg = {**entry.data, **entry.options}
        self.client = Client(self.cfg, context)
        self.lock = asyncio.Lock()
        self.operations = {}
        self.native = int(self.cfg.get("native", 1))
        self.tags = {int(i) for i in self.cfg.get("tags", "").split(",") if i.strip()}

    @asynccontextmanager
    async def operation(self, key, port=None, value=None):
        """Notify listeners without initiating a refresh or changing availability."""
        ticket = object()
        self.operations[ticket] = (key, port, value)
        try:
            self.async_update_listeners()
            async with self.lock:
                yield
        finally:
            del self.operations[ticket]
            self.async_update_listeners()

    def progress(self, key, port):
        for index, (field, target, _) in enumerate(self.operations.values()):
            if (key, port) == (field, target):
                return "queued" if index else "running"
        return None

    def mark_observed(self, fields):
        self.observed_at = datetime.now(timezone.utc).isoformat()
        self.observations.update(dict.fromkeys(fields, self.observed_at))

    async def remember(self, data):
        # Persist only parsed readings. Never store client credentials or cookies.
        try:
            saved = {
                k: {str(i): v for i, v in value.items()} if isinstance(value, dict) else value
                for k, value in data.items() if k != "identity"
            }
            saved["identity"] = {"firmwareStr": data.get("identity", {}).get("firmwareStr")}
            await self.store.async_save({"data": saved, "time": self.observed_at, "observations": self.observations.copy()})
        except Exception:
            logging.getLogger(__name__).exception("Could not save local state")

    async def _async_update_data(self):
        try:
            async with self.operation("refresh"):
                async with self.client.session():
                    data = await self.client.read()
                self.mark_observed(data)
                await self.remember(data)
                return data
        except ERRORS as exc:
            detail = explain(exc, self.client.stage)
            if not self.periodic and self.data is None:
                snapshot = await self.store.async_load()
                if snapshot:
                    logging.getLogger(__name__).warning(
                        "Initial read failed (%s). Using cached readings from %s.",
                        detail, snapshot["time"],
                    )
                    self.observed_at = snapshot["time"]
                    self.observations = snapshot.get("observations", dict.fromkeys(snapshot["data"], self.observed_at))
                    return restore(snapshot)
            raise UpdateFailed(detail) from exc

    async def write(self, key, value, port=None):
        async with self.operation(key, port, value):
            try:
                async with self.client.session():
                    current = await self.client.read(key)
                    verified = await self.client.change(current, key, value, port)
                    # Only merge previously observed fields after the live write.
                    data = {**(self.data or {}), **verified}
                    if port and key in ("profile", "enabled", "speed") and "link" in data:
                        # Negotiation can take seconds. Never claim a stale link speed.
                        data["link"] = {**data["link"], port: None if data["enabled"][port] else 0}
                    self.mark_observed(verified)
                    self.async_set_updated_data(data)
                await self.remember(data)
            except ERRORS as exc:
                detail = explain(exc, self.client.stage)
                if not self.periodic:
                    # A failed write can be partial. Keep controls usable for recovery.
                    self.observed_at = None
                    self.observations.clear()
                    self.async_set_updated_data(restore(None))
                    await self.store.async_remove()
                else:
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


async def async_remove_entry(hass, entry):
    await snapshot_store(hass, entry).async_remove()
