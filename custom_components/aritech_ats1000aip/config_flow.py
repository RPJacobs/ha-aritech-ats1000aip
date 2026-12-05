"""Configure an explicitly selected ATS panel without retaining the PIN."""

from dataclasses import asdict
from ipaddress import ip_address
import re

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.helpers import issue_registry
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .const import DEFAULT_PORT, DOMAIN, PENDING_CLIENTS
from .protocol import Client, PanelError, PanelFault, valid_pin

SECRET = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self):
        self._host = ""
        self._port = DEFAULT_PORT
        self._key = ""
        self._identity = None

    async def async_step_user(self, user_input=None):
        return await self._endpoint_form("user", user_input)

    async def async_step_reconfigure(self, user_input=None):
        entry = self._get_reconfigure_entry()
        self._host = entry.data["host"]
        self._port = entry.data["port"]
        return await self._endpoint_form("reconfigure", user_input)

    async def _endpoint_form(self, step, user_input):
        errors = {}
        if user_input is not None:
            try:
                self._host = str(ip_address(user_input["host"].strip()))
                self._port = user_input["port"]
            except ValueError:
                errors["host"] = "invalid_host"
            else:
                client = None
                try:
                    client = await Client.open(self._host, self._port)
                    self._identity = await client.identify()
                except PanelError:
                    errors["base"] = "cannot_identify"
                finally:
                    if client:
                        await client.close()
                if not errors:
                    await self.async_set_unique_id(self._identity.serial)
                    if step == "reconfigure":
                        self._abort_if_unique_id_mismatch()
                    else:
                        self._abort_if_unique_id_configured()
                    return await self.async_step_key()

        return self.async_show_form(
            step_id=step,
            data_schema=vol.Schema({
                vol.Required("host", default=self._host): str,
                vol.Required("port", default=self._port): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
            }),
            errors=errors,
        )

    async def async_step_key(self, user_input=None):
        errors = {}
        reconfigure = self.source == config_entries.SOURCE_RECONFIGURE
        if user_input is not None:
            self._key = user_input.get("key", "")
            if reconfigure and not self._key:
                self._key = self._get_reconfigure_entry().data["key"]
            if re.fullmatch(r"[0-9]{24}", self._key):
                return await self.async_step_pin()
            errors["key"] = "invalid_key"
        field = vol.Optional("key") if reconfigure else vol.Required("key")
        return self.async_show_form(
            step_id="key", data_schema=vol.Schema({field: SECRET}), errors=errors,
            description_placeholders={"model": self._identity.model, "firmware": self._identity.firmware},
        )

    async def async_step_pin(self, user_input=None):
        errors = {}
        if user_input is not None:
            pin = user_input["pin"]
            if not valid_pin(pin):
                errors["pin"] = "invalid_pin"
            else:
                client = None
                connected = False
                try:
                    if self.source == config_entries.SOURCE_RECONFIGURE:
                        entry = self._get_reconfigure_entry()
                        runtime = getattr(entry, "runtime_data", None)
                        if runtime:
                            await runtime.close()
                    client = await Client.open(self._host, self._port)
                    identity = await client.login(self._key, pin)
                    if identity.serial != self._identity.serial:
                        raise PanelError("A different ATS panel answered")
                    areas, zones = await client.inventory()
                    if areas:
                        connected = True
                    else:
                        errors["base"] = "no_areas"
                except PanelFault:
                    errors["base"] = "authentication_failed"
                except PanelError:
                    errors["base"] = "cannot_read"
                finally:
                    if client and not connected:
                        await client.close()

                if not errors:
                    info = {
                        **asdict(identity), "host": self._host, "port": self._port, "key": self._key,
                        "areas": [asdict(area) for area in areas], "zones": [asdict(zone) for zone in zones],
                    }
                    issue = f"default_credentials_{identity.serial}"
                    if self._key == "0" * 24 or pin in {"0000", "1234"}:
                        issue_registry.async_create_issue(
                            self.hass, DOMAIN, issue, is_fixable=False,
                            severity=issue_registry.IssueSeverity.WARNING, translation_key="default_credentials",
                        )
                    else:
                        issue_registry.async_delete_issue(self.hass, DOMAIN, issue)
                    pending = self.hass.data.setdefault(PENDING_CLIENTS, {})
                    if previous := pending.get(identity.serial):
                        await previous.close()
                    pending[identity.serial] = client
                    if self.source == config_entries.SOURCE_RECONFIGURE:
                        return self.async_update_reload_and_abort(self._get_reconfigure_entry(), data=info)
                    return self.async_create_entry(title=identity.name or identity.model, data=info)

        return self.async_show_form(
            step_id="pin", data_schema=vol.Schema({vol.Required("pin"): SECRET}), errors=errors,
        )
