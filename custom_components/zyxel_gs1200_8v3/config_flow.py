"""Local configuration and write permissions."""
import logging
import re
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from . import DOMAIN, ERRORS
from .api import Client, tls, PORTS, explain


class Flow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return Options()

    async def async_step_user(self, user_input=None):
        errors = {}
        detail = ""
        if user_input:
            host = user_input["host"].strip().lower()
            if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?", host):
                errors["host"] = "invalid_host"
            else:
                user_input["host"] = host
                await self.async_set_unique_id(host)
                self._abort_if_unique_id_configured()
                client = None
                try:
                    ctx = await self.hass.async_add_executor_job(tls, user_input["verify"])
                    client = Client(user_input, ctx)
                    async with client.session():
                        await client.read()
                except ERRORS as exc:
                    detail = explain(exc, client.stage if client else "TLS setup")
                    logging.getLogger(__name__).warning("Setup failed at %s", detail)
                    errors["base"] = "setup_failed"
                else:
                    return self.async_create_entry(title=host, data=user_input)
        return self.async_show_form(step_id="user", errors=errors,
            description_placeholders={"detail": detail}, data_schema=vol.Schema({
            vol.Required("host"): str,
            vol.Required("password"): selector.TextSelector({"type": "password"}),
            vol.Required("verify", default=True): bool,
        }))


class Options(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                tags = {int(v) for v in user_input.get("tags", "").split(",") if v.strip()}
                if user_input["native"] in tags or any(not 1 <= v <= 4094 for v in tags):
                    raise ValueError
            except ValueError:
                errors["tags"] = "invalid_tags"
            else:
                return self.async_create_entry(title="", data=user_input)
        cfg = self.config_entry.options
        return self.async_show_form(step_id="init", errors=errors, data_schema=vol.Schema({
            vol.Required("ports", default=cfg.get("ports", [])): selector.SelectSelector(
                {"multiple": True, "options": list(map(str, PORTS))}),
            vol.Required("native", default=cfg.get("native", 1)): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=4094)),
            vol.Optional("tags", default=cfg.get("tags", "")): str,
            vol.Required("system", default=cfg.get("system", False)): bool,
        }))
