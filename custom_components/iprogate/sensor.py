"""Diagnostic sensor describing the result of the latest open command."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import IproGateCoordinator
from .entity import IproGateEntity


async def async_setup_entry(hass, entry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: IproGateCoordinator = entry.runtime_data
    async_add_entities(IproGateLastCommandSensor(coordinator, device_id) for device_id in coordinator.client.gates)


class IproGateLastCommandSensor(IproGateEntity, SensorEntity):
    """States: idle, sending, acknowledged, timeout, failed.

    ``acknowledged`` means the device answered the command with RC3=T.  It is
    not a claim that the physical barrier reached a particular position.
    """

    _attr_translation_key = "last_command"
    _attr_icon = "mdi:message-check-outline"

    def __init__(self, coordinator: IproGateCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{DOMAIN}_{device_id}_last_command"

    @property
    def native_value(self) -> str:
        return self.gate.last_command.value

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        gate = self.gate
        return {
            "last_command_at": gate.last_command_at.isoformat() if gate.last_command_at else None,
            "last_acknowledged_at": gate.last_ack_at.isoformat() if gate.last_ack_at else None,
            "last_error": gate.last_error,
            "relay_pulse_active": gate.relay_on,
            "protocol_command": "RC3=T",
        }
