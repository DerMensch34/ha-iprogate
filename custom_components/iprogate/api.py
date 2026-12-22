"""Asynchronous IproGate client used by the Home Assistant integration.

This module deliberately has no Home Assistant imports so the transport can be
tested with a small fake WebSocket server.  It implements the subset of MQTT
3.1 the cabinet needs and keeps the vendor's application encryption in
``protocol.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum

import aiohttp
from aiohttp import WSMsgType

from .protocol import (
    COMMAND_OPEN,
    MQTT_HOST,
    QUERY_FIELDS,
    TOPIC_ACCOUNT_ONLINE,
    TOPIC_COMMAND_PREFIX,
    TOPIC_DEVICE_ONLINE_PREFIX,
    TOPIC_DEVICE_STATE_PREFIX,
    TOPIC_GUEST_ONLINE,
    TOPIC_LOGIN,
    TOPIC_SERVICE_STATUS,
    AuthenticationRejected,
    GateInfo,
    MQTTPacket,
    NoGatesError,
    ProtocolError,
    PublishMessage,
    build_connect,
    build_disconnect,
    build_pingreq,
    build_pingresp,
    build_puback,
    build_publish,
    build_subscribe,
    parse_login_response,
    parse_publish,
    parse_state_payload,
    try_parse_packet,
)

_LOGGER = logging.getLogger(__name__)

PING_INTERVAL = 5.0
READ_TIMEOUT = 25.0
CONNECT_TIMEOUT = 15.0
LOGIN_TIMEOUT = 15.0
ACK_TIMEOUT = 15.0


class IproGateConnectionError(Exception):
    """The MQTT session is unavailable or the broker rejected it."""


class IproGateCommandError(Exception):
    """A command could not be sent."""


class IproGateOfflineError(IproGateCommandError):
    """The barrier is known to be offline."""


class IproGateTimeoutError(IproGateCommandError):
    """The device did not acknowledge an open command in time."""


class IproGateNotConnectedError(IproGateCommandError):
    """The integration currently has no authenticated MQTT session."""


class CommandStatus(StrEnum):
    """Lifecycle of the most recent open command."""

    IDLE = "idle"
    SENDING = "sending"
    ACKNOWLEDGED = "acknowledged"
    TIMEOUT = "timeout"
    FAILED = "failed"


@dataclass(slots=True)
class GateState:
    """Mutable runtime state for one barrier."""

    info: GateInfo
    online: bool | None = None
    relay_on: bool | None = None
    relay_changed_at: datetime | None = None
    last_command: CommandStatus = CommandStatus.IDLE
    last_command_at: datetime | None = None
    last_ack_at: datetime | None = None
    last_error: str | None = None
    last_seen_at: datetime | None = None


@dataclass(slots=True)
class _PendingCommand:
    packet_id: int
    future: asyncio.Future[None]
    started_at: datetime


class IproGateClient:
    """Maintain an authenticated cabinet session and expose barrier state."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        phone: str,
        access_code: str,
        *,
        on_update: Callable[[], None] | None = None,
        on_auth_failure: Callable[[Exception], None] | None = None,
        url: str = MQTT_HOST,
    ) -> None:
        self._http = session
        self._phone = phone
        self._access_code = access_code
        self._url = url
        self._on_update = on_update
        self._on_auth_failure = on_auth_failure

        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._rx = bytearray()
        self._packet_id = 0
        self._user_id: str | None = None
        self._gates: dict[str, GateInfo] = {}
        self._states: dict[str, GateState] = {}
        self._pending: dict[str, _PendingCommand] = {}
        self._stop_requested = False
        self._has_connected = False
        self._last_pong = 0.0

        self.connected = False
        self.startup_error: Exception | None = None
        self.ready_event = asyncio.Event()

    # ------------------------------------------------------------------
    # Public, read-only helpers
    # ------------------------------------------------------------------

    @property
    def gate_infos(self) -> tuple[GateInfo, ...]:
        return tuple(self._gates.values())

    @property
    def gates(self) -> dict[str, GateState]:
        return self._states

    def snapshot(self) -> dict[str, GateState]:
        """Return a shallow-copied snapshot safe to hand to the coordinator."""

        return {gate_id: replace(state) for gate_id, state in self._states.items()}

    def _notify(self) -> None:
        if self._on_update is not None:
            try:
                self._on_update()
            except Exception:  # pragma: no cover - callback from HA layer
                _LOGGER.exception("State update callback failed")

    def _next_id(self) -> int:
        self._packet_id = self._packet_id % 65535 + 1
        return self._packet_id

    async def wait_ready(self) -> None:
        await self.ready_event.wait()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Maintain the connection until cancelled."""

        backoff = 1
        try:
            while not self._stop_requested:
                try:
                    await self._open_and_login()
                except asyncio.CancelledError:
                    raise
                except (AuthenticationRejected, NoGatesError) as err:
                    self.startup_error = err
                    self.connected = False
                    self._set_all_offline()
                    if not self.ready_event.is_set():
                        self.ready_event.set()
                    else:
                        self._fail_pending(err)
                        if self._on_auth_failure is not None:
                            self._on_auth_failure(err)
                    self._notify()
                    return
                except Exception as err:
                    self.connected = False
                    self.startup_error = err
                    self._set_all_offline()
                    self._fail_pending(err)
                    if not self.ready_event.is_set():
                        self.ready_event.set()
                        self._notify()
                        return
                    self._notify()
                    _LOGGER.debug("IproGate connection failed: %s", type(err).__name__)
                else:
                    self.connected = True
                    self.startup_error = None
                    self._has_connected = True
                    backoff = 1
                    if not self.ready_event.is_set():
                        self.ready_event.set()
                    self._notify()
                    ping_task = asyncio.create_task(self._ping_loop(self._ws), name="iprogate-ping")
                    try:
                        await self._receive_loop()
                    except asyncio.CancelledError:
                        raise
                    except Exception as err:
                        _LOGGER.debug("IproGate session ended: %s", type(err).__name__)
                        self._fail_pending(err)
                    finally:
                        ping_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await ping_task
                        self.connected = False
                        self._set_all_offline()
                        self._notify()
                        await self._close_transport()
                if self._stop_requested:
                    break
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)
        finally:
            self.connected = False
            self._set_all_offline()
            await self._close_transport()

    async def async_request_stop(self) -> None:
        """Ask the run loop to exit and close the socket."""

        self._stop_requested = True
        await self._close_transport()

    async def _close_transport(self) -> None:
        ws = self._ws
        self._ws = None
        if ws is not None and not ws.closed:
            with contextlib.suppress(Exception):
                await ws.send_bytes(build_disconnect())
            with contextlib.suppress(Exception):
                await ws.close()

    def _set_all_offline(self) -> None:
        for state in self._states.values():
            state.online = None
            state.relay_on = None

    def _fail_pending(self, err: Exception) -> None:
        pending = list(self._pending.items())
        self._pending.clear()
        for gate_id, cmd in pending:
            state = self._states.get(gate_id)
            if state is not None:
                state.last_command = CommandStatus.FAILED
                state.last_error = "connection_lost"
            if not cmd.future.done():
                cmd.future.set_exception(IproGateConnectionError("Connection lost while waiting for acknowledgement"))

    # ------------------------------------------------------------------
    # Low-level MQTT over WebSocket
    # ------------------------------------------------------------------

    async def _send_raw(self, payload: bytes) -> None:
        ws = self._ws
        if ws is None or ws.closed:
            raise IproGateConnectionError("MQTT session is not connected")
        try:
            await ws.send_bytes(payload)
        except Exception as err:
            raise IproGateConnectionError("Could not write to MQTT session") from err

    async def _read_packet(self, timeout: float | None = READ_TIMEOUT) -> MQTTPacket:
        ws = self._ws
        if ws is None or ws.closed:
            raise IproGateConnectionError("MQTT session is not connected")
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            parsed = try_parse_packet(self._rx)
            if parsed is not None:
                packet, consumed = parsed
                del self._rx[:consumed]
                return packet
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                raise TimeoutError("Timed out waiting for MQTT packet")
            try:
                msg = await ws.receive(timeout=remaining) if remaining is not None else await ws.receive()
            except TimeoutError as err:
                raise TimeoutError("Timed out waiting for MQTT packet") from err
            if msg.type == WSMsgType.BINARY:
                self._rx.extend(msg.data)
            elif msg.type == WSMsgType.TEXT:
                # The broker has only ever been observed sending binary frames.
                raise ProtocolError("Unexpected text frame from MQTT broker")
            elif msg.type == WSMsgType.PING:
                await ws.pong(msg.data)
            elif msg.type == WSMsgType.PONG:
                continue
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED):
                raise IproGateConnectionError("WebSocket closed by server")
            elif msg.type == WSMsgType.ERROR:
                raise IproGateConnectionError("WebSocket transport error")
            else:
                continue

    async def _handle_control(self, packet: MQTTPacket) -> bool:
        """Answer server pings and return True if the packet was consumed."""

        if packet.packet_type == 12:  # PINGREQ
            await self._send_raw(build_pingresp())
            return True
        if packet.packet_type == 13:  # PINGRESP
            self._last_pong = time.monotonic()
            return True
        return False

    async def _receive_loop(self) -> None:
        while True:
            packet = await self._read_packet(READ_TIMEOUT)
            if await self._handle_control(packet):
                continue
            if packet.packet_type == 3:
                message = parse_publish(packet)
                if message.qos == 1 and message.packet_id is not None:
                    await self._send_raw(build_puback(message.packet_id))
                self._handle_publish(message)
            elif packet.packet_type == 4:
                # Broker receipt for our QoS-1 PUBLISH.  Device acknowledgment
                # arrives separately as PUBLISH RC3=T on d/<device>.
                continue
            elif packet.packet_type == 9:
                continue
            elif packet.packet_type == 14:
                raise IproGateConnectionError("Broker sent DISCONNECT")
            else:
                _LOGGER.debug("Ignoring MQTT packet type %s", packet.packet_type)

    async def _ping_loop(self, ws: aiohttp.ClientWebSocketResponse | None) -> None:
        if ws is None:
            return
        while not ws.closed:
            await asyncio.sleep(PING_INTERVAL)
            if ws.closed:
                return
            try:
                await ws.send_bytes(build_pingreq())
            except Exception:
                return

    # ------------------------------------------------------------------
    # Connection and authentication
    # ------------------------------------------------------------------

    async def _open_and_login(self) -> None:
        self._rx.clear()
        self._packet_id = 0
        self._pending.clear()
        self._ws = await asyncio.wait_for(
            self._http.ws_connect(self._url, protocols=("mqtt",), autoping=True, max_msg_size=0),
            timeout=CONNECT_TIMEOUT,
        )
        try:
            client_suffix = "G" + secrets.token_hex(16)[:31]
            client_id = "Mqtt:" + client_suffix
            await self._send_raw(build_connect(client_id))
            while True:
                packet = await self._read_packet(CONNECT_TIMEOUT)
                if await self._handle_control(packet):
                    continue
                if packet.packet_type == 2:
                    if len(packet.body) < 2 or packet.body[1] != 0:
                        code = packet.body[1] if len(packet.body) >= 2 else -1
                        raise IproGateConnectionError(f"Broker refused MQTT connection (code {code})")
                    break
                if packet.packet_type == 3:
                    # Should not normally arrive before CONNACK; ignore.
                    continue

            # Follow the working web-client bootstrap: guest service topics,
            # guest presence, then login on S/serv after subscribing for the
            # reply on servweb/<phone>.
            await self._send_raw(build_subscribe(self._next_id(), [f"servreg/{client_suffix}"]))
            await self._send_raw(build_subscribe(self._next_id(), [TOPIC_SERVICE_STATUS]))
            await self._send_raw(
                build_publish(
                    self._next_id(),
                    TOPIC_GUEST_ONLINE,
                    "1,0,0",
                    qos=1,
                    encrypt_topic=False,
                )
            )
            await self._send_raw(build_publish(self._next_id(), TOPIC_ACCOUNT_ONLINE, "1,0,0"))
            await self._send_raw(build_subscribe(self._next_id(), [f"servweb/{self._phone}"]))
            await self._send_raw(
                build_publish(
                    self._next_id(),
                    TOPIC_LOGIN,
                    f"bgag={self._phone}|{self._access_code}",
                )
            )

            result = await self._await_login_response()
            self._apply_login(result)

            await self._send_raw(build_subscribe(self._next_id(), [f"p/{self._user_id}"]))
            for gate in self._gates.values():
                await self._send_raw(build_subscribe(self._next_id(), [f"D/{gate.device_id}"]))
                await self._send_raw(build_subscribe(self._next_id(), [f"d/{gate.device_id}"]))
                await self._send_raw(
                    build_publish(
                        self._next_id(),
                        f"{TOPIC_COMMAND_PREFIX}{gate.device_id}",
                        f"PH={self._user_id},{QUERY_FIELDS}",
                    )
                )
        except BaseException:
            await self._close_transport()
            raise

    async def _await_login_response(self):
        deadline = time.monotonic() + LOGIN_TIMEOUT
        expected_topic = f"servweb/{self._phone}"
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise IproGateConnectionError("Timed out waiting for login response")
            try:
                packet = await self._read_packet(remaining)
            except TimeoutError as err:
                raise IproGateConnectionError("Timed out waiting for login response") from err
            if await self._handle_control(packet):
                continue
            if packet.packet_type == 3:
                message = parse_publish(packet)
                if message.qos == 1 and message.packet_id is not None:
                    await self._send_raw(build_puback(message.packet_id))
                if message.topic == expected_topic:
                    return parse_login_response(message.payload)
            elif packet.packet_type == 14:
                raise IproGateConnectionError("Broker disconnected during login")

    def _apply_login(self, result) -> None:
        previous = self._states
        self._user_id = result.user_id
        self._gates = {gate.device_id: gate for gate in result.gates}
        self._states = {gate.device_id: GateState(info=gate) for gate in result.gates}
        for device_id, state in self._states.items():
            old = previous.get(device_id)
            if old is not None:
                state.last_command = old.last_command
                state.last_command_at = old.last_command_at
                state.last_ack_at = old.last_ack_at
                state.last_error = old.last_error

    # ------------------------------------------------------------------
    # Incoming application messages
    # ------------------------------------------------------------------

    def _handle_publish(self, message: PublishMessage) -> None:
        topic = message.topic
        now = datetime.now(UTC)
        changed = False
        if topic.startswith(TOPIC_DEVICE_ONLINE_PREFIX):
            device_id = topic[len(TOPIC_DEVICE_ONLINE_PREFIX) :]
            state = self._states.get(device_id)
            if state is None:
                return
            state.online = message.payload.strip() == "1"
            state.last_seen_at = now
            changed = True
        elif topic.startswith(TOPIC_DEVICE_STATE_PREFIX):
            device_id = topic[len(TOPIC_DEVICE_STATE_PREFIX) :]
            state = self._states.get(device_id)
            if state is None:
                return
            fields = parse_state_payload(message.payload)
            state.last_seen_at = now
            if "R1" in fields:
                state.relay_on = fields["R1"] == "1"
                state.relay_changed_at = now
                changed = True
            ack = fields.get("RC3")
            if ack == "T":
                state.last_ack_at = now
                pending = self._pending.pop(device_id, None)
                if pending is not None and not pending.future.done():
                    state.last_command = CommandStatus.ACKNOWLEDGED
                    state.last_error = None
                    pending.future.set_result(None)
                    changed = True
            # RC3=W1/3 etc. are configuration values, not a successful open.
        if changed:
            self._notify()

    async def async_open(self, device_id: str) -> None:
        """Send RC3=T and wait up to 15 seconds for the device's RC3=T ack."""

        state = self._states.get(device_id)
        if state is None:
            raise IproGateCommandError("Unknown barrier")
        if not self.connected or self._ws is None or self._ws.closed or self._user_id is None:
            raise IproGateNotConnectedError("The IproGate session is not connected")
        if state.online is False:
            now = datetime.now(UTC)
            state.last_command = CommandStatus.FAILED
            state.last_command_at = now
            state.last_error = "offline"
            self._notify()
            raise IproGateOfflineError("The barrier is offline")
        if not state.info.button1_enabled:
            raise IproGateCommandError("Button 1 is disabled for this barrier")
        if device_id in self._pending:
            raise IproGateCommandError("An open command is already awaiting acknowledgement")

        loop = asyncio.get_running_loop()
        packet_id = self._next_id()
        cmd = _PendingCommand(packet_id=packet_id, future=loop.create_future(), started_at=datetime.now(UTC))
        self._pending[device_id] = cmd
        state.last_command = CommandStatus.SENDING
        state.last_command_at = cmd.started_at
        state.last_error = None
        self._notify()
        try:
            await self._send_raw(
                build_publish(
                    packet_id,
                    f"{TOPIC_COMMAND_PREFIX}{device_id}",
                    f"PH={self._user_id},{COMMAND_OPEN}",
                )
            )
        except Exception as err:
            self._pending.pop(device_id, None)
            state.last_command = CommandStatus.FAILED
            state.last_error = "send_failed"
            self._notify()
            raise IproGateConnectionError("Could not send the open command") from err

        try:
            await asyncio.wait_for(asyncio.shield(cmd.future), timeout=ACK_TIMEOUT)
        except TimeoutError as err:
            if self._pending.get(device_id) is cmd:
                self._pending.pop(device_id, None)
            if not cmd.future.done():
                cmd.future.cancel()
            state.last_command = CommandStatus.TIMEOUT
            state.last_error = "ack_timeout"
            self._notify()
            raise IproGateTimeoutError("The device did not acknowledge the open command") from err
        except IproGateConnectionError:
            # _fail_pending already set the state and inserted the exception.
            raise
