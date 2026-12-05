"""Configure the panel, zone monitoring, and SIA+ receiver."""

from contextlib import asynccontextmanager
from dataclasses import asdict
from ipaddress import ip_address
import re

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import issue_registry
from homeassistant.helpers.selector import (
    SelectSelector, SelectSelectorConfig, SelectSelectorMode,
    TextSelector, TextSelectorConfig, TextSelectorType,
)

from .const import DEFAULT_PORT, DOMAIN, PENDING_AREA_STATES
from .protocol import Client, PanelError, PanelFault, Zone, valid_pin

PANEL_KEY = TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="off"))
PANEL_PIN = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="one-time-code"))
SECRET = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="new-password"))
DEFAULT_PINS = {"0000", "1234"}


@asynccontextmanager
async def suspend_panel_session(entry):
    runtime = getattr(entry, "runtime_data", None)
    if runtime is not None:
        async with runtime.async_suspend_for_setup():
            yield
    else:
        yield


def monitor_zone_hints(data):
    return [
        Zone(zone["index"], zone["name"], tuple(zone["areas"]), zone.get("zone_type"))
        for zone in data.get("zones", ())
    ]


def stored_zones(zones):
    results = []
    for zone in zones:
        data = asdict(zone)
        if zone.zone_type is None:
            del data["zone_type"]
        results.append(data)
    return results


async def read_monitor_zones(panel_data, pin, known_zones=(), *, entry=None):
    async with suspend_panel_session(entry):
        client = await Client.open(panel_data["host"], panel_data["port"])
        try:
            identity = await client.login(panel_data["key"], pin, monitor_only=True)
            if identity.serial != panel_data["serial"]:
                raise PanelError("A different ATS panel answered")
            return await client.monitor_zones(known_zones)
        finally:
            await client.close()


def update_default_credentials_issue(hass, serial, *, default_credentials):
    issue = f"default_credentials_{serial}"
    if default_credentials:
        issue_registry.async_create_issue(
            hass, DOMAIN, issue, is_fixable=False,
            severity=issue_registry.IssueSeverity.WARNING, translation_key="default_credentials",
        )
    else:
        issue_registry.async_delete_issue(hass, DOMAIN, issue)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return IntegrationOptions()

    def __init__(self):
        self._host = ""
        self._port = DEFAULT_PORT
        self._key = ""
        self._identity = None

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                self._host = str(ip_address(user_input["host"].strip()))
                self._port = user_input["port"]
            except ValueError:
                errors["host"] = "invalid_host"
            else:
                try:
                    await self._identify_panel()
                except PanelError:
                    errors["base"] = "cannot_identify"
                if not errors:
                    await self.async_set_unique_id(self._identity.serial)
                    self._abort_if_unique_id_configured()
                    return await self.async_step_key()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required("host", default=self._host): str,
                vol.Required("port", default=self._port): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
            }),
            errors=errors,
        )

    async def async_step_key(self, user_input=None):
        errors = {}
        if user_input is not None:
            key = user_input["key"].strip()
            if re.fullmatch(r"[0-9]{24}", key):
                self._key = key
                return await self.async_step_pin()
            errors["key"] = "invalid_key"
        return self.async_show_form(
            step_id="key", data_schema=vol.Schema({vol.Required("key"): PANEL_KEY}), errors=errors,
            description_placeholders={"model": self._identity.model, "firmware": self._identity.firmware},
        )

    async def _identify_panel(self, entry=None):
        async with suspend_panel_session(entry):
            client = await Client.open(self._host, self._port)
            try:
                self._identity = await client.identify()
            finally:
                await client.close()

    async def async_step_reconfigure(self, user_input=None):
        entry = self._get_reconfigure_entry()
        current = entry.data
        runtime = getattr(entry, "runtime_data", None)
        errors = {}
        host, port, shown_key = current["host"], current["port"], current["key"]
        if user_input is None:
            if runtime is not None:
                await runtime.async_disconnect()
        else:
            host, port = user_input["host"], user_input["port"]
            key = user_input.get("key", "").strip() or current["key"]
            try:
                host = str(ip_address(host.strip()))
            except ValueError:
                errors["host"] = "invalid_host"
            if not re.fullmatch(r"[0-9]{24}", key):
                errors["key"] = "invalid_key"
            else:
                shown_key = key
            if not errors:
                changed = {"host": host, "port": port, "key": key}
                if all(value == current[name] for name, value in changed.items()):
                    if runtime is not None:
                        await runtime.async_disconnect()
                    return self.async_update_reload_and_abort(entry, reload_even_if_entry_is_unchanged=False)
                self._host, self._port, self._key = host, port, key
                try:
                    await self._identify_panel(entry)
                except PanelError:
                    errors["base"] = "cannot_identify"
                else:
                    await self.async_set_unique_id(self._identity.serial)
                    self._abort_if_unique_id_mismatch()
                    if pin := current.get("monitor_pin"):
                        try:
                            endpoint = {**changed, "serial": self._identity.serial}
                            zones = await read_monitor_zones(endpoint, pin, monitor_zone_hints(current), entry=entry)
                        except PanelError:
                            zones = []
                        if zones:
                            latest = entry.data
                            if any(latest.get(name) != current.get(name) for name in (*changed, "monitor_pin")):
                                errors["base"] = "connection_changed"
                            else:
                                data = {**latest, **asdict(self._identity), **changed, "zones": stored_zones(zones)}
                                if key == "0" * 24:
                                    update_default_credentials_issue(self.hass, self._identity.serial, default_credentials=True)
                                return self.async_update_reload_and_abort(entry, data=data)
                    if not errors:
                        return await self.async_step_pin()

        return self.async_show_form(
            step_id="reconfigure", errors=errors,
            data_schema=vol.Schema({
                vol.Required("host", default=host): str,
                vol.Required("port", default=port): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
                vol.Optional("key", default=shown_key): PANEL_KEY,
            }),
        )

    async def async_step_pin(self, user_input=None):
        errors = {}
        save_monitor_pin = False
        entry = self._get_reconfigure_entry() if self.source == config_entries.SOURCE_RECONFIGURE else None
        if user_input is not None:
            pin = user_input["pin"]
            save_monitor_pin = entry is None and user_input.get("save_monitor_pin", False)
            if not valid_pin(pin):
                errors["pin"] = "invalid_pin"
            elif entry is not None and pin == entry.data.get("monitor_pin"):
                errors["pin"] = "separate_control_pin"
            else:
                try:
                    result = await self._prepare_configuration(pin, save_monitor_pin, entry)
                except PanelFault:
                    errors["base"] = "monitor_access_denied" if save_monitor_pin else "authentication_failed"
                except PanelError:
                    errors["base"] = "cannot_read"
                else:
                    if result is not None:
                        return result
                    errors["base"] = "no_monitor_zones" if save_monitor_pin else "no_areas"

        fields = {vol.Required("pin"): PANEL_PIN}
        if entry is None:
            fields[vol.Optional("save_monitor_pin", default=save_monitor_pin)] = bool
        return self.async_show_form(step_id="pin", errors=errors, data_schema=vol.Schema(fields))

    async def _prepare_configuration(self, pin, save_monitor_pin, entry=None):
        areas_state = {}
        async with suspend_panel_session(entry):
            client = await Client.open(self._host, self._port)
            try:
                identity = await client.login(self._key, pin, monitor_only=save_monitor_pin)
                if identity.serial != self._identity.serial:
                    raise PanelError("A different ATS panel answered")
                data = {
                    "zones": [], **(entry.data if entry is not None else {}),
                    **asdict(identity), "host": self._host, "port": self._port,
                    "key": self._key,
                }
                if save_monitor_pin:
                    zones = await client.monitor_zones()
                    if not zones:
                        return None
                    areas = await client.monitor_areas(zones)
                    data.update(monitor_pin=pin, zones=stored_zones(zones))
                else:
                    areas, _ = await client.inventory()
                    if not areas:
                        return None
                    if not data.get("monitor_pin"):
                        for area in areas:
                            try:
                                areas_state[area.index] = await client.area_state(area.index)
                            except PanelFault:
                                continue
                            except PanelError:
                                break
                data["areas"] = [asdict(area) for area in areas]
            finally:
                await client.close()

        default_credentials = self._key == "0" * 24 or pin in DEFAULT_PINS or data.get("monitor_pin") in DEFAULT_PINS
        if entry is not None:
            self._record_panel_state(data, areas_state, default_credentials)
            return self.async_update_reload_and_abort(entry, data=data)

        self._panel_data = data
        self._area_states = areas_state
        self._default_credentials = default_credentials
        return await self.async_step_pac()

    def _record_panel_state(self, data, areas_state, default_credentials):
        serial = data["serial"]
        update_default_credentials_issue(self.hass, serial, default_credentials=default_credentials)
        if areas_state:
            self.hass.data.setdefault(PENDING_AREA_STATES, {})[serial] = areas_state

    async def async_step_pac(self, user_input=None):
        return pac_step(self, user_input, self._panel_data["areas"], self._create_panel_entry)

    def _create_panel_entry(self, settings):
        data = self._panel_data
        self._abort_if_unique_id_configured()
        self._record_panel_state(data, self._area_states, self._default_credentials)
        return self.async_create_entry(
            title=data["name"] or data["model"], data=data, options={"pac": settings} if settings else {},
        )


class IntegrationOptions(config_entries.OptionsFlowWithReload):
    """Configure zone monitoring and the optional OH receiver."""

    async def async_step_init(self, user_input=None):
        return self.async_show_menu(step_id="init", menu_options=["monitoring", "pac"])

    async def async_step_monitoring(self, user_input=None):
        entry = self.config_entry
        current = entry.data
        enabled = bool(current.get("monitor_pin"))
        errors = {}
        if user_input is not None:
            enabled = user_input["enabled"]
            if not enabled:
                replacement = {**current, "zones": []}
                replacement.pop("monitor_pin", None)
                return self._save_monitoring(entry, replacement)

            pin = user_input.get("monitor_pin", "")
            if not pin and current.get("monitor_pin"):
                return self.async_abort(reason="monitoring_saved")
            if not valid_pin(pin):
                errors["monitor_pin"] = "invalid_pin"
            else:
                try:
                    zones = await read_monitor_zones(current, pin, monitor_zone_hints(current), entry=entry)
                except PanelFault:
                    errors["base"] = "monitor_access_denied"
                except PanelError:
                    errors["base"] = "monitor_unavailable"
                else:
                    if not zones:
                        errors["base"] = "no_monitor_zones"
                    elif any(current.get(field) != entry.data.get(field) for field in ("serial", "host", "port", "key")):
                        errors["base"] = "connection_changed"
                    else:
                        replacement = {**entry.data, "monitor_pin": pin, "zones": stored_zones(zones)}
                        if pin in DEFAULT_PINS:
                            update_default_credentials_issue(self.hass, current["serial"], default_credentials=True)
                        return self._save_monitoring(entry, replacement)

        return self.async_show_form(
            step_id="monitoring", errors=errors,
            data_schema=vol.Schema({
                vol.Required("enabled", default=enabled): bool,
                vol.Optional("monitor_pin"): PANEL_PIN,
            }),
        )

    def _save_monitoring(self, entry, data):
        entries = self.hass.config_entries
        if entries.async_update_entry(entry, data=data):
            entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(reason="monitoring_saved")

    async def async_step_pac(self, user_input=None):
        entry = self.config_entry
        return pac_step(self, user_input, entry.data["areas"], self._save_pac, entry=entry)

    def _save_pac(self, settings):
        options = dict(self.config_entry.options)
        if settings:
            options["pac"] = settings
        else:
            options.pop("pac", None)
        return self.async_create_entry(data=options)


def pac_step(flow, user_input, areas, finish, *, entry=None):
    """Show the same receiver settings at setup and when editing an existing panel."""
    current = entry.options.get("pac", {}) if entry is not None else {}
    legacy = {}
    for sia_entry in flow.hass.config_entries.async_entries("sia"):
        if sia_entry.data.get("protocol") != "OH":
            continue
        for account in sia_entry.data.get("accounts", ()):
            key = (sia_entry.data["port"], str(account["account"]).upper())
            legacy[key] = (sia_entry, account)
    defaults = dict(current)
    if not defaults and len(legacy) == 1:
        (port, account), (_, old) = next(iter(legacy.items()))
        defaults.update(port=port, account=account, interval=old.get("ping_interval", 1))
    area_names = {a["index"]: a["name"] for a in areas}
    default_area = next(iter(area_names)) if len(area_names) == 1 else 0
    errors = {}
    if user_input is not None:
        if not user_input["enabled"]:
            return finish(None)
        account = user_input["account"].strip().upper()
        port = user_input["port"]
        matching = legacy.get((port, account))
        if not re.fullmatch(r"[A-F0-9]{3,16}", account):
            errors["account"] = "invalid_account"
        elif any(e.disabled_by is None and e.data.get("port") == port
                 for e in flow.hass.config_entries.async_entries("sia")):
            errors["port"] = "receiver_in_use"
        elif any(e is not entry and e.disabled_by is None
                 and e.options.get("pac", {}).get("port") == port
                 for e in flow.hass.config_entries.async_entries(DOMAIN)):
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
                return finish(settings)
        defaults.update(user_input)
    return flow.async_show_form(
        step_id="pac", errors=errors,
        data_schema=vol.Schema({
            vol.Required("enabled", default=defaults.get("enabled", bool(current))): bool,
            vol.Required("port", default=defaults.get("port", 12301)):
                vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
            vol.Required("account", default=defaults.get("account", "123456")): str,
            vol.Required("interval", default=defaults.get("interval", 1)):
                vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
            vol.Required("area", default=str(defaults.get("area", default_area))):
                SelectSelector(SelectSelectorConfig(
                    options=[
                        {"value": "0", "label": "No area"},
                        *({"value": str(i), "label": f"{i} · {name}"} for i, name in area_names.items()),
                    ],
                    mode=SelectSelectorMode.DROPDOWN, translation_key="pac_area",
                )),
            vol.Optional("key"): SECRET,
        }),
    )
