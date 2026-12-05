"""Standalone Aritech Advisor Advanced ATS1000A-IP integration."""

from asyncio import CancelledError

from .const import PENDING_AREA_STATES, PLATFORMS


async def async_setup_entry(hass, entry) -> bool:
    from homeassistant.const import EVENT_HOMEASSISTANT_STOP
    from .coordinator import Coordinator, Snapshot
    pending = hass.data.setdefault(PENDING_AREA_STATES, {})
    initial_areas = pending.pop(entry.data["serial"], {})
    coordinator = Coordinator(hass, entry, None)
    entry.runtime_data = coordinator
    if settings := entry.options.get("pac"):
        from .pac import Pac
        coordinator.pac = Pac(hass, entry, settings)
    async def shutdown(_event=None):
        await coordinator.close()
        if coordinator.pac is not None:
            await coordinator.pac.close()

    try:
        if coordinator.monitor_pin:
            await coordinator.async_refresh()
        elif initial_areas:
            coordinator.async_set_updated_data(Snapshot(initial_areas, {}))
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        if coordinator.pac is not None:
            await coordinator.pac.start()
    except (Exception, CancelledError):
        await shutdown()
        raise

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, shutdown))
    return True


async def async_unload_entry(hass, entry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    if entry.runtime_data.pac is not None:
        await entry.runtime_data.pac.close()
    await entry.runtime_data.close()
    return True
