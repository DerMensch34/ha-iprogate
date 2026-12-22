"""Shared entity base for the IproGate integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import GateState
from .const import DOMAIN
from .coordinator import IproGateCoordinator


class IproGateEntity(CoordinatorEntity[IproGateCoordinator]):
    """Base entity tied to one barrier object from the account."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: IproGateCoordinator, device_id: str) -> None:
        super().__init__(coordinator)
        self._device_id = device_id
        info = coordinator.client.gates[device_id].info
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            manufacturer="IproGate",
            name=info.name,
            model=info.model,
            serial_number=device_id,
        )

    @property
    def gate(self) -> GateState:
        """Return the current state snapshot from the coordinator."""

        return self.coordinator.data[self._device_id]

    @property
    def available(self) -> bool:
        return super().available and self._device_id in self.coordinator.data
