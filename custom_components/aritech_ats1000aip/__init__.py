"""Standalone Aritech Advisor Advanced ATS1000A-IP integration."""

from .const import PENDING_CLIENTS, PLATFORMS


async def async_setup_entry(hass, entry) -> bool:
    from .coordinator import Coordinator
    pending = hass.data.setdefault(PENDING_CLIENTS, {})
    client = pending.pop(entry.data["serial"], None)
    coordinator = Coordinator(hass, entry, client)
    entry.runtime_data = coordinator
    if client:
        await coordinator.async_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass, entry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.close()
    return True
