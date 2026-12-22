"""Button entity for opening an IproGate barrier."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import (
    IproGateCommandError,
    IproGateConnectionError,
    IproGateNotConnectedError,
    IproGateOfflineError,
    IproGateTimeoutError,
)
from .const import DOMAIN
from .coordinator import IproGateCoordinator
from .entity import IproGateEntity


async def async_setup_entry(hass, entry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: IproGateCoordinator = entry.runtime_data
    async_add_entities(IproGateOpenButton(coordinator, device_id) for device_id in coordinator.client.gates)


class IproGateOpenButton(IproGateEntity, ButtonEntity):
    """Momentary open command (the cabinet's Button 1, payload RC3=T)."""

    _attr_translation_key = "open_gate"
    _attr_icon = "mdi:gate-open"

    def __init__(self, coordinator: IproGateCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{DOMAIN}_{device_id}_open"

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        return {"provider_button_label": self.gate.info.button1_name}

    async def async_press(self) -> None:
        try:
            await self.coordinator.async_open(self._device_id)
        except IproGateOfflineError as err:
            raise HomeAssistantError("The barrier is offline according to the last status update") from err
        except IproGateTimeoutError as err:
            raise HomeAssistantError(
                "The open command was sent, but the device did not acknowledge it within 15 seconds"
            ) from err
        except IproGateNotConnectedError as err:
            raise HomeAssistantError("The IproGate session is not connected") from err
        except IproGateConnectionError as err:
            raise HomeAssistantError("The open command could not be sent") from err
        except IproGateCommandError as err:
            raise HomeAssistantError(str(err)) from err
