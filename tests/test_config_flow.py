"""Config and re-auth flow tests using a dummy credential-check client."""

from __future__ import annotations

import asyncio
import importlib
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")
from homeassistant import config_entries  # noqa: E402
from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from tests.fakes import ACCESS_CODE, PHONE, FakeService, FakeSession  # noqa: E402

DOMAIN = "iprogate"


@pytest.fixture(autouse=True)
def _component_path(hass, enable_custom_integrations):
    """Make this repository's custom_components visible to the HA test loader."""

    pkg = sys.modules["custom_components"]
    path = str(Path(__file__).resolve().parents[1] / "custom_components")
    if path not in pkg.__path__:
        pkg.__path__.append(path)


def _fake_client_class(error: Exception | None = None):
    class FakeFlowClient:
        startup_error = None
        instances = 0

        def __init__(self, session, phone, access_code):  # noqa: ANN001
            type(self).instances += 1
            self.phone = phone
            self.access_code = access_code

        async def run(self):  # noqa: ANN201
            if error is not None:
                self.startup_error = error
            await asyncio.Event().wait()

        async def wait_ready(self):  # noqa: ANN201
            return None

        async def async_request_stop(self):  # noqa: ANN201
            return None

    FakeFlowClient.startup_error = None
    return FakeFlowClient


async def _prepare_patched_components() -> tuple[type, object]:

    coordinator_module = importlib.import_module("custom_components.iprogate.coordinator")
    config_flow_module = importlib.import_module("custom_components.iprogate.config_flow")
    return config_flow_module, coordinator_module


async def test_user_flow_normalizes_phone_and_creates_entry(hass: HomeAssistant, enable_custom_integrations) -> None:
    config_flow, coordinator = await _prepare_patched_components()
    fake = _fake_client_class()
    service = FakeService()
    session = FakeSession(service)
    with (
        patch.object(config_flow, "IproGateClient", fake),
        patch.object(config_flow, "async_get_clientsession", return_value=session),
        patch.object(coordinator, "async_get_clientsession", return_value=session),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        assert result["type"] is FlowResultType.FORM
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"phone": "+7 (900) 123-45-67", "access_code": ACCESS_CODE},
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["title"] == "IproGate"
        assert result["data"] == {"phone": PHONE, "access_code": ACCESS_CODE}
        await hass.async_block_till_done()
        entry = result["result"]
        assert entry.state is ConfigEntryState.LOADED
        assert fake.instances == 1
        await hass.config_entries.async_unload(entry.entry_id)


async def test_user_flow_reports_invalid_credentials(hass: HomeAssistant, enable_custom_integrations) -> None:
    config_flow, _ = await _prepare_patched_components()
    from custom_components.iprogate.protocol import AuthenticationRejected

    fake = _fake_client_class(AuthenticationRejected("invalid"))
    with (
        patch.object(config_flow, "IproGateClient", fake),
        patch.object(config_flow, "async_get_clientsession", return_value=FakeSession(FakeService())),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"phone": PHONE, "access_code": "wrong-code"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_user_flow_reports_invalid_phone(hass: HomeAssistant, enable_custom_integrations) -> None:
    config_flow, _ = await _prepare_patched_components()
    fake = _fake_client_class()
    with patch.object(config_flow, "IproGateClient", fake):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"phone": "123", "access_code": ACCESS_CODE}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"phone": "invalid_phone"}
    assert fake.instances == 0


async def test_reauth_updates_access_code(hass: HomeAssistant, enable_custom_integrations) -> None:
    config_flow, coordinator = await _prepare_patched_components()
    from custom_components.iprogate.protocol import AuthenticationRejected

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="IproGate",
        data={"phone": PHONE, "access_code": "old-code"},
        unique_id="test-account",
    )
    entry.add_to_hass(hass)
    assert entry.state is ConfigEntryState.NOT_LOADED

    # The reauth credential check must reject the old code, then accept the
    # new code via the same dummy client.
    class SwitchingClient:
        startup_error = AuthenticationRejected("invalid")

        def __init__(self, session, phone, access_code):  # noqa: ANN001
            self.phone = phone
            self.access_code = access_code

        async def run(self):  # noqa: ANN201
            await asyncio.Event().wait()

        async def wait_ready(self):  # noqa: ANN201
            return None

        async def async_request_stop(self):  # noqa: ANN201
            return None

    fake = SwitchingClient
    fake.startup_error = AuthenticationRejected("invalid")
    service = FakeService()
    session = FakeSession(service)
    with (
        patch.object(config_flow, "IproGateClient", fake),
        patch.object(config_flow, "async_get_clientsession", return_value=session),
        patch.object(coordinator, "async_get_clientsession", return_value=session),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": entry.entry_id,
            },
            data=entry.data,
        )
        assert result["type"] is FlowResultType.FORM
        fake.startup_error = None
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"access_code": "new-code"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["access_code"] == "new-code"
    await hass.async_block_till_done()
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)
