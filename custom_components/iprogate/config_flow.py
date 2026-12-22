"""Config and re-authentication flows for IproGate."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import IproGateClient, IproGateConnectionError
from .const import CONF_ACCESS_CODE, CONF_PHONE, DOMAIN
from .protocol import AuthenticationRejected, NoGatesError, normalize_phone

_LOGGER = logging.getLogger(__name__)

PHONE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PHONE): TextSelector(),
        vol.Required(CONF_ACCESS_CODE): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
    }
)
CODE_SCHEMA = vol.Schema(
    {vol.Required(CONF_ACCESS_CODE): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))}
)


def _unique_id_for_phone(phone: str) -> str:
    """Return a stable, non-reversible account identifier for the registry."""

    return hashlib.sha256(phone.encode("ascii")).hexdigest()[:24]


def _masked_phone(phone: str) -> str:
    if len(phone) <= 4:
        return "••••"
    return f"•••• {phone[-4:]}"


class IproGateConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle adding an IproGate web account."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                phone = normalize_phone(user_input[CONF_PHONE])
            except ValueError:
                errors[CONF_PHONE] = "invalid_phone"
            else:
                access_code = user_input[CONF_ACCESS_CODE]
                try:
                    await self._async_validate(phone, access_code)
                except AuthenticationRejected as err:
                    errors["base"] = "account_blocked" if err.reason == "blocked" else "invalid_auth"
                except NoGatesError:
                    errors["base"] = "no_gates"
                except (TimeoutError, IproGateConnectionError, aiohttp.ClientError, OSError):
                    errors["base"] = "cannot_connect"
                except Exception:
                    _LOGGER.exception("Unexpected error while validating IproGate credentials")
                    errors["base"] = "unknown"
                else:
                    await self.async_set_unique_id(_unique_id_for_phone(phone))
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title="IproGate",
                        data={CONF_PHONE: phone, CONF_ACCESS_CODE: access_code},
                    )
        return self.async_show_form(step_id="user", data_schema=PHONE_SCHEMA, errors=errors)

    async def async_step_reauth(self, entry_data: Any) -> ConfigFlowResult:
        """Start re-authentication when the saved access code is no longer valid."""

        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry_id = self.context.get("entry_id")
        entry = self.hass.config_entries.async_get_entry(entry_id) if entry_id else None
        if entry is None:
            return self.async_abort(reason="unknown")

        if user_input is not None:
            access_code = user_input[CONF_ACCESS_CODE]
            try:
                await self._async_validate(entry.data[CONF_PHONE], access_code)
            except AuthenticationRejected as err:
                errors["base"] = "account_blocked" if err.reason == "blocked" else "invalid_auth"
            except NoGatesError:
                errors["base"] = "no_gates"
            except (TimeoutError, IproGateConnectionError, aiohttp.ClientError, OSError):
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error while re-authenticating IproGate")
                errors["base"] = "unknown"
            else:
                return self.async_update_reload_and_abort(entry, data_updates={CONF_ACCESS_CODE: access_code})

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=CODE_SCHEMA,
            errors=errors,
            description_placeholders={"account": _masked_phone(entry.data[CONF_PHONE])},
        )

    async def _async_validate(self, phone: str, access_code: str) -> None:
        """Log in with a throwaway client and stop it afterwards."""

        client = IproGateClient(async_get_clientsession(self.hass), phone, access_code)
        task = self.hass.async_create_background_task(client.run(), name="iprogate-credential-check")
        try:
            await asyncio.wait_for(client.wait_ready(), timeout=30)
            if client.startup_error is not None:
                raise client.startup_error
        finally:
            await client.async_request_stop()
            if not task.done():
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
