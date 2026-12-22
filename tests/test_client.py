from __future__ import annotations

import asyncio
import contextlib

import pytest
from iprogate import api
from iprogate.api import CommandStatus, IproGateClient, IproGateNotConnectedError, IproGateTimeoutError
from iprogate.protocol import AuthenticationRejected

from .fakes import ACCESS_CODE, DEVICE_ID, PHONE, FakeService, FakeSession


async def _start(service: FakeService):
    session = FakeSession(service)
    client = IproGateClient(session, PHONE, ACCESS_CODE)
    task = asyncio.create_task(client.run())
    await asyncio.wait_for(client.wait_ready(), 2)
    return client, task


async def _stop(client: IproGateClient, task: asyncio.Task) -> None:
    await client.async_request_stop()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task


async def _wait_for(predicate, timeout: float = 2.0) -> None:
    for _ in range(int(timeout / 0.01)):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not reached in time")


async def test_login_pushes_online_and_accepts_open_command() -> None:
    service = FakeService()
    client, task = await _start(service)
    try:
        assert client.startup_error is None
        assert client.connected is True
        assert list(client.gates) == [DEVICE_ID]
        await _wait_for(lambda: client.gates[DEVICE_ID].online is not None)
        state = client.gates[DEVICE_ID]
        assert state.online is True
        assert state.info.button1_name == "Кнопка №1"
        assert state.info.name == "Тестовый шлагбаум"
        assert state.last_command is CommandStatus.IDLE

        await asyncio.wait_for(client.async_open(DEVICE_ID), 2)
        state = client.gates[DEVICE_ID]
        assert state.last_command is CommandStatus.ACKNOWLEDGED
        assert state.last_ack_at is not None
        await asyncio.sleep(0.05)
        assert client.gates[DEVICE_ID].last_command is CommandStatus.ACKNOWLEDGED
        assert not hasattr(client.gates[DEVICE_ID], "relay_on")
        assert service.commands == [f"PH={PHONE},RC3=T"]
        assert f"p/{PHONE}" in service.subscriptions
        assert f"D/{DEVICE_ID}" in service.subscriptions
        assert f"d/{DEVICE_ID}" in service.subscriptions
    finally:
        await _stop(client, task)


async def test_initial_configuration_and_foreign_activity_are_not_ack() -> None:
    service = FakeService()
    client, task = await _start(service)
    try:
        await _wait_for(lambda: client.gates[DEVICE_ID].online is not None)
        # The initial RC3=W1/3 value is configuration and must leave the
        # command state at idle.  R1 and RC3=T broadcasts from somebody
        # else's request must not be mistaken for our own command or ack.
        state = client.gates[DEVICE_ID]
        assert state.last_command is CommandStatus.IDLE
        assert state.last_ack_at is None
        await service.broadcast_foreign_activity()
        await asyncio.sleep(0.05)
        assert state.last_command is CommandStatus.IDLE
        assert state.last_ack_at is None
    finally:
        await _stop(client, task)


async def test_auth_rejection_is_reported() -> None:
    service = FakeService(reject_code="0")
    client, task = await _start(service)
    try:
        assert isinstance(client.startup_error, AuthenticationRejected)
        assert client.startup_error.reason == "invalid"
        assert client.connected is False
        await asyncio.wait_for(task, 2)
    finally:
        await _stop(client, task)


async def test_blocked_account_is_reported() -> None:
    service = FakeService(reject_code="1")
    client, task = await _start(service)
    try:
        assert isinstance(client.startup_error, AuthenticationRejected)
        assert client.startup_error.reason == "blocked"
    finally:
        await _stop(client, task)


async def test_open_timeout_updates_status_without_raising_generic_error(monkeypatch) -> None:
    monkeypatch.setattr(api, "ACK_TIMEOUT", 0.05)
    service = FakeService(answer_command=False)
    client, task = await _start(service)
    try:
        await _wait_for(lambda: client.gates[DEVICE_ID].online is not None)
        with pytest.raises(IproGateTimeoutError):
            await client.async_open(DEVICE_ID)
        assert client.gates[DEVICE_ID].last_command is CommandStatus.TIMEOUT
    finally:
        await _stop(client, task)


async def test_open_when_offline_fails_without_publishing() -> None:
    service = FakeService(online="0")
    client, task = await _start(service)
    try:
        await _wait_for(lambda: client.gates[DEVICE_ID].online is not None)
        assert client.gates[DEVICE_ID].online is False
        with pytest.raises(api.IproGateOfflineError):
            await client.async_open(DEVICE_ID)
        assert service.commands == []
        assert client.gates[DEVICE_ID].last_command is CommandStatus.FAILED
    finally:
        await _stop(client, task)


async def test_open_after_disconnect_raises_not_connected() -> None:
    service = FakeService()
    client, task = await _start(service)
    try:
        await _wait_for(lambda: client.gates[DEVICE_ID].online is not None)
    finally:
        await _stop(client, task)
    assert client.connected is False
    with pytest.raises(IproGateNotConnectedError):
        await client.async_open(DEVICE_ID)


async def test_reconnects_and_restores_online_state_after_server_drop() -> None:
    service = FakeService()
    client, task = await _start(service)
    try:
        await _wait_for(lambda: client.gates[DEVICE_ID].online is not None)
        assert service.connections == 1
        await service.drop()
        await _wait_for(lambda: service.connections >= 2, timeout=4.0)
        await _wait_for(
            lambda: client.connected and client.gates[DEVICE_ID].online is True,
            timeout=4.0,
        )
        assert client.startup_error is None
        logins = [payload for action, payload in service.record if action == "LOGIN"]
        assert logins == [f"bgag={PHONE}|{ACCESS_CODE}", f"bgag={PHONE}|{ACCESS_CODE}"]
    finally:
        await _stop(client, task)
