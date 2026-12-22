"""Privacy-preserving diagnostics for IproGate."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import VERSION


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Return diagnostics without account, phone, object or device identifiers."""

    coordinator = entry.runtime_data
    gates = coordinator.data or {}
    return {
        "integration_version": VERSION,
        "connected": coordinator.client.connected,
        "last_update_success": coordinator.last_update_success,
        "entry_data_redacted": True,
        "gates": [
            {
                "online": state.online,
                "relay_pulse_active": state.relay_on,
                "last_command": state.last_command.value,
                "last_error_type": state.last_error,
                "has_command_timestamp": state.last_command_at is not None,
                "has_acknowledgement_timestamp": state.last_ack_at is not None,
                "last_seen_at": state.last_seen_at.isoformat() if state.last_seen_at else None,
            }
            for state in gates.values()
        ],
    }
