"""Home Assistant integration tests run against the in-memory fake service.

These tests only run when pytest-homeassistant-custom-component is installed
(CI installs requirements_test_ha.txt).  The transport tests in test_client.py
do not need Home Assistant.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")
from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from .fakes import ACCESS_CODE, DEVICE_ID, PHONE, FakeService, FakeSession  # noqa: E402

DOMAIN = "iprogate"
_COMPONENT_PATH = str(Path(__file__).resolve().parents[1] / "custom_components")


async def _wait_for_state(hass: HomeAssistant, entity_id: str, expected: str, timeout: float = 3.0) -> None:
    for _ in range(int(timeout / 0.02)):
        state = hass.states.get(entity_id)
        if state is not None and state.state == expected:
            return
        await asyncio.sleep(0.02)
    state = hass.states.get(entity_id)
    raise AssertionError(f"{entity_id} did not reach {expected!r}, last state: {state}")


async def test_setup_entities_and_command_roundtrip(hass: HomeAssistant, enable_custom_integrations) -> None:
    """Config entry loads, online state arrives, button press is acknowledged."""

    service = FakeService()
    session = FakeSession(service)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="IproGate",
        data={  # keys intentionally mirror custom_components/iprogate/const.py
            "phone": PHONE,
            "access_code": ACCESS_CODE,
        },
        unique_id="test-account",
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    legacy_relay = registry.async_get_or_create(
        "binary_sensor",
        DOMAIN,
        f"iprogate_{DEVICE_ID}_relay_pulse",
        suggested_object_id="old_barrier_relay_pulse",
        config_entry=entry,
    )
    legacy_entity_id = legacy_relay.entity_id

    # The Home Assistant pytest plugin replaces ``custom_components`` with its
    # own testing_config namespace.  Add this repository's directory so the
    # actual integration can be imported by the test.
    custom_components_pkg = sys.modules["custom_components"]
    if _COMPONENT_PATH not in custom_components_pkg.__path__:
        custom_components_pkg.__path__.append(_COMPONENT_PATH)
    coordinator_module = importlib.import_module("custom_components.iprogate.coordinator")
    with patch.object(coordinator_module, "async_get_clientsession", return_value=session):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    entries = er.async_entries_for_config_entry(registry, entry.entry_id)
    # Three entities must exist for a single gate: button, online and status.
    # The retired relay-pulse entity from 0.1.0 must have been removed.
    assert len(entries) == 3
    assert registry.async_get(legacy_entity_id) is None
    assert not any(e.unique_id.endswith("_relay_pulse") for e in entries)
    button_entry = next(e for e in entries if e.unique_id.endswith("_open"))
    online_entry = next(e for e in entries if e.unique_id.endswith("_online"))
    status_entry = next(e for e in entries if e.unique_id.endswith("_last_command"))

    await _wait_for_state(hass, online_entry.entity_id, "on")
    await _wait_for_state(hass, status_entry.entity_id, "idle")

    await hass.services.async_call("button", "press", {"entity_id": button_entry.entity_id}, blocking=True)
    await _wait_for_state(hass, status_entry.entity_id, "acknowledged")
    attributes = hass.states.get(status_entry.entity_id).attributes
    assert "relay_pulse_active" not in attributes
    assert service.commands == [f"PH={PHONE},RC3=T"]

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
