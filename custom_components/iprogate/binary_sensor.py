"""Binary sensor exposing device connectivity.

There is no barrier-position sensor in the cabinet protocol.  Relay events
are broadcasts affecting every client of the device, so they are deliberately
ignored rather than exposed as an opening counter or diagnostic entity.
"""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import IproGateCoordinator
from .entity import IproGateEntity


async def async_setup_entry(hass, entry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: IproGateCoordinator = entry.runtime_data
    async_add_entities(IproGateOnlineSensor(coordinator, device_id) for device_id in coordinator.client.gates)


class IproGateOnlineSensor(IproGateEntity, BinarySensorEntity):
    """Device connectivity as reported by the account on D/<device>."""

    _attr_translation_key = "online"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, coordinator: IproGateCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{DOMAIN}_{device_id}_online"

    @property
    def is_on(self) -> bool | None:
        return self.gate.online

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        attrs: dict[str, str] = {}
        if self.gate.last_seen_at is not None:
            attrs["last_message_at"] = self.gate.last_seen_at.isoformat()
        return attrs
