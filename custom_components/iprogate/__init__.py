"""IproGate barrier integration for Home Assistant."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN  # noqa: F401 - re-exported for convenience
from .coordinator import IproGateCoordinator

PLATFORMS: list[Platform] = [
    Platform.BUTTON,
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
]


def _async_remove_retired_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the obsolete relay-pulse entity created by version 0.1.0."""

    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.platform == DOMAIN and (entity.unique_id or "").endswith("_relay_pulse"):
            registry.async_remove(entity.entity_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up IproGate from a config entry."""

    _async_remove_retired_entities(hass, entry)
    coordinator = IproGateCoordinator(hass, entry)
    try:
        await coordinator.async_config_entry_first_refresh()
    except BaseException:
        await coordinator.async_shutdown()
        raise
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload an IproGate config entry."""

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: IproGateCoordinator = entry.runtime_data
        await coordinator.async_shutdown()
    return unload_ok
