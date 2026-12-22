"""Home Assistant coordinator bridging the IproGate push client."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING

from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import GateState, IproGateClient, IproGateConnectionError
from .const import CONF_ACCESS_CODE, CONF_PHONE
from .protocol import AuthenticationRejected

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


class IproGateCoordinator(DataUpdateCoordinator[dict[str, GateState]]):
    """Own the long-lived cabinet session and publish pushed state changes."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, name="IproGate", update_interval=None)
        self.config_entry = entry
        self._task: asyncio.Task[None] | None = None
        self._shutting_down = False
        self.client = IproGateClient(
            async_get_clientsession(hass),
            entry.data[CONF_PHONE],
            entry.data[CONF_ACCESS_CODE],
            on_update=self._handle_client_update,
            on_auth_failure=self._handle_auth_failure,
        )

    async def _async_update_data(self) -> dict[str, GateState]:
        """Start the push client and wait for the first successful login."""

        if self._task is None or self._task.done():
            self._task = self.hass.async_create_background_task(self.client.run(), name="iprogate-session")
        try:
            await asyncio.wait_for(self.client.wait_ready(), timeout=30)
        except TimeoutError as err:
            await self.async_shutdown()
            raise ConfigEntryNotReady("Timed out connecting to IproGate") from err

        err = self.client.startup_error
        if err is not None:
            await self.async_shutdown()
            if isinstance(err, AuthenticationRejected):
                raise ConfigEntryAuthFailed("IproGate rejected the phone number or access code") from err
            raise ConfigEntryNotReady(f"Unable to connect to IproGate: {type(err).__name__}") from err
        return self.client.snapshot()

    def _handle_client_update(self) -> None:
        if self._shutting_down:
            return
        if self.client.connected:
            self.async_set_updated_data(self.client.snapshot())
        elif self.client.startup_error is not None:
            self.async_set_update_error(self._as_error(self.client.startup_error))
        else:
            self.async_set_update_error(IproGateConnectionError("IproGate connection is reconnecting"))

    def _handle_auth_failure(self, err: Exception) -> None:
        if self._shutting_down:
            return
        self.async_set_update_error(err)
        self.hass.async_create_task(self.config_entry.async_start_reauth(self.hass))

    @staticmethod
    def _as_error(err: Exception) -> Exception:
        if isinstance(err, Exception):
            return err
        return IproGateConnectionError("IproGate session failed")

    async def async_open(self, device_id: str) -> None:
        await self.client.async_open(device_id)

    async def async_shutdown(self) -> None:
        """Stop the background session and close the WebSocket."""

        if self._shutting_down:
            return
        self._shutting_down = True
        await self.client.async_request_stop()
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await super().async_shutdown()
