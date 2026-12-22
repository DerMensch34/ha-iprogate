"""Binary sensors exposing device connectivity and the relay pulse.

There is no barrier-position sensor in the cabinet protocol.  The relay pulse
is the momentary output of the controller and must not be presented as a
physical open/closed state.
"""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import IproGateCoordinator
from .entity import IproGateEntity


async def async_setup_entry(hass, entry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: IproGateCoordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = []
    for device_id in coordinator.client.gates:
        entities.append(IproGateOnlineSensor(coordinator, device_id))
        entities.append(IproGateRelayPulseSensor(coordinator, device_id))
    async_add_entities(entities)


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


class IproGateRelayPulseSensor(IproGateEntity, BinarySensorEntity):
    """Momentary R1 output pulse; diagnostic only, not barrier position."""

    _attr_translation_key = "relay_pulse"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:electric-switch"

    def __init__(self, coordinator: IproGateCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{DOMAIN}_{device_id}_relay_pulse"

    @property
    def is_on(self) -> bool | None:
        return self.gate.relay_on

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        attrs: dict[str, str] = {"not_barrier_position": "true"}
        if self.gate.relay_changed_at is not None:
            attrs["changed_at"] = self.gate.relay_changed_at.isoformat()
        return attrs
