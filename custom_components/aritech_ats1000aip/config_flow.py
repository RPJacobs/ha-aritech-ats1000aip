"""Configure the panel and, optionally, a separate zone monitoring PIN."""

from contextlib import asynccontextmanager
from dataclasses import asdict
import hmac
from ipaddress import ip_address
import re
from secrets import token_bytes

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import issue_registry
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .const import DEFAULT_PORT, DOMAIN, PENDING_CLIENTS
from .protocol import Client, PanelError, PanelFault, valid_pin

SECRET = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
DEFAULT_PINS = {"0000", "1234"}


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return PacOptions()

    def __init__(self):
        self._host = ""
        self._port = DEFAULT_PORT
        self._key = ""
        self._identity = None
        self._setup_data = None
        self._setup_zones = []
        self._setup_pin_digest = None
        self._setup_pin_salt = token_bytes(32)
        self._default_credentials = False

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
                try:
                    async with self._setup_access():
                        client = await Client.open(self._host, self._port)
                        try:
                            self._identity = await client.identify()
                        finally:
                            await client.close()
                except PanelError:
                    errors["base"] = "cannot_identify"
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

    @asynccontextmanager
    async def _setup_access(self):
        if self.source == config_entries.SOURCE_RECONFIGURE:
            runtime = getattr(self._get_reconfigure_entry(), "runtime_data", None)
            if runtime is not None:
                async with runtime.async_suspend_for_setup():
                    yield
                return
        yield

    async def async_step_pin(self, user_input=None):
        errors = {}
        save_monitor_pin = False
        if self.source == config_entries.SOURCE_RECONFIGURE:
            save_monitor_pin = bool(self._get_reconfigure_entry().data.get("monitor_pin"))
        if user_input is not None:
            pin = user_input["pin"]
            save_monitor_pin = user_input.get("save_monitor_pin", save_monitor_pin)
            if not valid_pin(pin):
                errors["pin"] = "invalid_pin"
            else:
                try:
                    result = await self._prepare_configuration(pin, save_monitor_pin)
                except PanelFault:
                    errors["base"] = "authentication_failed"
                except PanelError:
                    errors["base"] = "cannot_read"
                else:
                    if result is not None:
                        return result
                    errors["base"] = "no_areas"

        return self.async_show_form(
            step_id="pin", errors=errors,
            data_schema=vol.Schema({
                vol.Required("pin"): SECRET,
                vol.Optional("save_monitor_pin", default=save_monitor_pin): bool,
            }),
        )

    async def _prepare_configuration(self, pin, save_monitor_pin):
        async with self._setup_access():
            client = await Client.open(self._host, self._port)
            keep_client = False
            try:
                identity = await client.login(self._key, pin)
                if identity.serial != self._identity.serial:
                    raise PanelError("A different ATS panel answered")
                areas, zones = await client.inventory()
                if not areas:
                    return None
                self._setup_data = {
                    **asdict(identity), "host": self._host, "port": self._port,
                    "key": self._key, "areas": [asdict(area) for area in areas], "zones": [],
                }
                self._default_credentials = self._key == "0" * 24 or pin in DEFAULT_PINS
                if not save_monitor_pin:
                    result = await self._finish_configuration(client=client)
                    keep_client = True
                    return result
                self._setup_zones = zones
                self._setup_pin_digest = hmac.digest(self._setup_pin_salt, pin.encode(), "sha256")
            finally:
                if not keep_client:
                    await client.close()
        return await self.async_step_monitor_pin()

    async def async_step_monitor_pin(self, user_input=None):
        errors = {}
        if user_input is not None:
            pin = user_input.get("monitor_pin", "")
            if not pin:
                return await self._finish_configuration()
            if not valid_pin(pin):
                errors["monitor_pin"] = "invalid_pin"
            elif hmac.compare_digest(self._setup_pin_digest, hmac.digest(self._setup_pin_salt, pin.encode(), "sha256")):
                errors["monitor_pin"] = "separate_monitor_pin"
            else:
                try:
                    async with self._setup_access():
                        client = await Client.open(self._host, self._port)
                        try:
                            identity = await client.login(self._key, pin, monitor_only=True)
                            if identity.serial != self._identity.serial:
                                raise PanelError("A different ATS panel answered")
                            zones = await client.monitor_zones(self._setup_zones)
                        finally:
                            await client.close()
                except PanelFault:
                    errors["base"] = "monitor_access_denied"
                except PanelError:
                    errors["base"] = "cannot_read"
                else:
                    if zones:
                        self._setup_data["monitor_pin"] = pin
                        self._setup_data["zones"] = [asdict(zone) for zone in zones]
                        self._default_credentials |= pin in DEFAULT_PINS
                        return await self._finish_configuration()
                    errors["base"] = "no_monitor_zones"

        return self.async_show_form(
            step_id="monitor_pin", errors=errors, data_schema=vol.Schema({vol.Optional("monitor_pin"): SECRET}),
        )

    async def _finish_configuration(self, client=None):
        data, self._setup_data = self._setup_data, None
        self._setup_zones = []
        self._setup_pin_digest = None
        serial = data["serial"]
        issue = f"default_credentials_{serial}"
        if self._default_credentials:
            issue_registry.async_create_issue(
                self.hass, DOMAIN, issue, is_fixable=False,
                severity=issue_registry.IssueSeverity.WARNING, translation_key="default_credentials",
            )
        else:
            issue_registry.async_delete_issue(self.hass, DOMAIN, issue)
        pending = self.hass.data.setdefault(PENDING_CLIENTS, {})
        if previous := pending.pop(serial, None):
            await previous.close()
        if client is not None:
            pending[serial] = client
        if self.source == config_entries.SOURCE_RECONFIGURE:
            # Replace the entry data so deselecting monitoring removes its stored PIN.
            return self.async_update_reload_and_abort(self._get_reconfigure_entry(), data=data)
        return self.async_create_entry(title=data["name"] or data["model"], data=data)


class PacOptions(config_entries.OptionsFlowWithReload):
    """Set up one dedicated OH receiver without changing the panel configuration."""

    async def async_step_init(self, user_input=None):
        opts = self.config_entry.options
        current = opts.get("pac", {})
        legacy = {}
        for entry in self.hass.config_entries.async_entries("sia"):
            if entry.data.get("protocol") != "OH":
                continue
            for account in entry.data.get("accounts", ()):
                key = (entry.data["port"], str(account["account"]).upper())
                legacy[key] = (entry, account)
        defaults = dict(current)
        if not defaults and len(legacy) == 1:
            (port, account), (_, old) = next(iter(legacy.items()))
            defaults.update(port=port, account=account, interval=old.get("ping_interval", 1))
        areas = {a["index"]: a["name"] for a in self.config_entry.data["areas"]}
        default_area = next(iter(areas)) if len(areas) == 1 else 0
        errors = {}
        if user_input is not None:
            data = dict(opts)
            if not user_input["enabled"]:
                data.pop("pac", None)
                return self.async_create_entry(data=data)
            account = user_input["account"].strip().upper()
            port = user_input["port"]
            matching = legacy.get((port, account))
            if not re.fullmatch(r"[A-F0-9]{3,16}", account):
                errors["account"] = "invalid_account"
            elif any(e.disabled_by is None and e.data.get("port") == port
                     for e in self.hass.config_entries.async_entries("sia")):
                errors["port"] = "receiver_in_use"
            elif any(e.entry_id != self.config_entry.entry_id and e.disabled_by is None
                     and e.options.get("pac", {}).get("port") == port
                     for e in self.hass.config_entries.async_entries(DOMAIN)):
                errors["port"] = "receiver_in_use"
            else:
                same = current.get("account") == account and current.get("port") == port
                settings = {
                    "port": port, "account": account, "interval": user_input["interval"],
                    "area": int(user_input["area"]),
                }
                # Only inherit secrets for the explicitly selected receiver/account.
                key = user_input.get("key") or (current.get("key") if same else None)
                ignore_time = current.get("ignore_timestamps", False) if same else False
                if matching:
                    old_entry, old_account = matching
                    key = key or old_account.get("encryption_key")
                    ignore_time = old_entry.options.get("accounts", {}).get(account, {}).get("ignore_timestamps", False)
                if key and (not key.isascii() or len(key) not in (16, 24, 32)):
                    errors["key"] = "invalid_pac_key"
                else:
                    if key:
                        settings["key"] = key
                    settings["ignore_timestamps"] = ignore_time
                    data["pac"] = settings
                    return self.async_create_entry(data=data)
            defaults.update(user_input)
        return self.async_show_form(
            step_id="init", errors=errors,
            data_schema=vol.Schema({
                vol.Required("enabled", default=defaults.get("enabled", bool(current))): bool,
                vol.Required("port", default=defaults.get("port", 12301)):
                    vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
                vol.Required("account", default=defaults.get("account", "")): str,
                vol.Required("interval", default=defaults.get("interval", 1)):
                    vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
                vol.Required("area", default=str(defaults.get("area", default_area))):
                    vol.In({"0": "—", **{str(i): f"{i} · {name}" for i, name in areas.items()}}),
                vol.Optional("key"): SECRET,
            }),
        )
