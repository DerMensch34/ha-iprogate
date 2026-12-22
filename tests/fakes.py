"""Small in-memory fake of the iprogate MQTT/WebSocket service for unit tests."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field

from aiohttp import WSMsgType
from iprogate.protocol import (
    TYPE_CONNACK,
    TYPE_DISCONNECT,
    TYPE_PINGREQ,
    TYPE_PUBLISH,
    TYPE_SUBSCRIBE,
    build_pingresp,
    build_puback,
    build_publish,
    decode_wire_topic,
    parse_publish,
    try_parse_packet,
)

PHONE = "79001234567"
ACCESS_CODE = "test-access-code"
DEVICE_ID = "0123456789ab"


def vendor_b64(value: str) -> str:
    """Encode a login-response field the way the vendor server does."""

    return base64.b64encode(value.encode("utf-8")).decode("ascii").replace("+", "-").replace("/", "@").replace("=", ":")


def make_login_payload(
    *,
    phone: str = PHONE,
    access_code: str = ACCESS_CODE,
    device_id: str = DEVICE_ID,
    name: str = "Тестовый шлагбаум",
    model: str = "Шлагбаум-4.0",
    enabled1: str = "1",
    extra_objects: list[tuple[str, str, str]] | None = None,
) -> str:
    """Build a synthetic login response with one real gate and empty slots."""

    fields = [phone, access_code, f'"{vendor_b64("test-user")}"', "1", "white", "1"]
    objects = [(device_id, name, model)]
    for extra_id, extra_name, extra_model in extra_objects or []:
        objects.append((extra_id, extra_name, extra_model))
    for did, dname, dmodel in objects:
        fields.append(
            "/".join(
                [
                    did,
                    f'"{vendor_b64(dmodel)}"',
                    "U",
                    f'"{vendor_b64(dname)}"',
                    f'"{vendor_b64("Реле №1")}"',
                    enabled1,
                    f'"{vendor_b64("Не используется")}"',
                    "1",
                    f'"{vendor_b64("Кнопка №1")}"',
                    f'"{vendor_b64("Кнопка №2")}"',
                ]
            )
        )
    for _ in range(3):
        fields.append(
            "/".join(
                [
                    "",
                    f'"{vendor_b64("0")}"',
                    "",
                    f'"{vendor_b64("Объект")}"',
                    f'"{vendor_b64("Не используется")}"',
                    "1",
                    f'"{vendor_b64("Не используется")}"',
                    "1",
                    f'"{vendor_b64("Кнопка №1")}"',
                    f'"{vendor_b64("Кнопка №2")}"',
                ]
            )
        )
    return "bgag=" + "|".join(fields)


@dataclass
class _FakeMessage:
    type: WSMsgType
    data: bytes = b""


@dataclass
class FakeService:
    """Minimal MQTT 3.1 server for login, state and command tests."""

    phone: str = PHONE
    access_code: str = ACCESS_CODE
    device_id: str = DEVICE_ID
    login_payload: str | None = None
    gate_name: str = "Тестовый шлагбаум"
    online: str = "1"
    enabled1: str = "1"
    reject_code: str | None = None
    answer_command: bool = True
    record: list[tuple[str, str]] = field(default_factory=list)
    subscriptions: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    ws: FakeWebSocket | None = None
    connections: int = 0
    _next_server_id: int = 1

    def _next_id(self) -> int:
        value = self._next_server_id
        self._next_server_id = self._next_server_id % 65535 + 1
        return value

    async def _send(self, data: bytes) -> None:
        assert self.ws is not None
        await self.ws.incoming.put(_FakeMessage(WSMsgType.BINARY, data))

    def _publish(
        self,
        topic: str,
        payload: str,
        *,
        qos: int = 1,
    ) -> bytes:
        return build_publish(
            self._next_id() if qos else 0,
            topic,
            payload,
            qos=qos,
        )

    async def handle(self, data: bytes, ws: FakeWebSocket) -> None:
        parsed = try_parse_packet(data)
        if parsed is None:
            raise AssertionError("Fake server received a fragmented/invalid MQTT packet")
        packet, consumed = parsed
        assert consumed == len(data)

        if packet.packet_type == 1:  # CONNECT
            await self._send(b"\x20\x02\x00\x00")
            return
        if packet.packet_type == TYPE_SUBSCRIBE:
            pid = int.from_bytes(packet.body[:2], "big")
            pos = 2
            topics = []
            while pos < len(packet.body):
                length = int.from_bytes(packet.body[pos : pos + 2], "big")
                wire = packet.body[pos + 2 : pos + 2 + length].decode("utf-8")
                pos += 2 + length + 1
                clear, _ = decode_wire_topic(wire)
                topics.append(clear)
            self.subscriptions.extend(topics)
            self.record.append(("SUBSCRIBE", ",".join(topics)))
            await self._send(bytes([0x90, 3]) + pid.to_bytes(2, "big") + b"\x01")
            return
        if packet.packet_type == TYPE_PUBLISH:
            msg = parse_publish(packet)
            if msg.qos == 1 and msg.packet_id is not None:
                await self._send(build_puback(msg.packet_id))
            if msg.topic == "S/serv":
                self.record.append(("LOGIN", msg.payload))
                if self.reject_code is not None:
                    await self._send(self._publish(f"servweb/{self.phone}", f"bgag={self.reject_code}", qos=0))
                elif msg.payload == f"bgag={self.phone}|{self.access_code}":
                    payload = self.login_payload or make_login_payload(
                        phone=self.phone,
                        access_code=self.access_code,
                        device_id=self.device_id,
                        name=self.gate_name,
                        enabled1=self.enabled1,
                    )
                    await self._send(self._publish(f"servweb/{self.phone}", payload, qos=0))
                else:
                    await self._send(self._publish(f"servweb/{self.phone}", "bgag=0", qos=0))
                return
            if msg.topic == f"a/{self.device_id}":
                self.record.append(("DEVICE_COMMAND", msg.payload))
                if msg.payload == f"PH={self.phone},RC3=T":
                    self.commands.append(msg.payload)
                    if self.answer_command:
                        await self._send(self._publish(f"d/{self.device_id}", "RC3=T"))
                        await self._send(self._publish(f"d/{self.device_id}", "R1=1"))
                        await self._send(self._publish(f"d/{self.device_id}", "R1=0"))
                elif msg.payload.endswith(",Gph,RC3,RC4,RC3n,RC4n,Dn"):
                    await self._send(self._publish(f"D/{self.device_id}", self.online))
                    await self._send(
                        self._publish(
                            f"d/{self.device_id}",
                            'RC3=W1/3,RC4=0,RC3n="",RC4n="",Dn="VGVzdA=="',
                        )
                    )
            return
        if packet.packet_type == TYPE_PINGREQ:
            await self._send(build_pingresp())
            return
        if packet.packet_type == TYPE_DISCONNECT:
            self.record.append(("DISCONNECT", ""))
            ws.closed = True
            await ws.incoming.put(_FakeMessage(WSMsgType.CLOSE))
            return
        if packet.packet_type == TYPE_CONNACK:
            return

    async def drop(self) -> None:
        """Abruptly close the current WebSocket from the server side."""

        ws = self.ws
        if ws is not None:
            ws.closed = True
            await ws.incoming.put(_FakeMessage(WSMsgType.CLOSE))

    async def broadcast_foreign_activity(self) -> None:
        """Send relay and ack broadcasts unrelated to this client's request.

        The device state topic is shared, so relay and acknowledgement frames
        can be caused by another client pressing the same physical button.
        """

        assert self.ws is not None
        for payload in ("R1=1", "R1=0", "RC3=T"):
            await self._send(self._publish(f"d/{self.device_id}", payload))


class FakeWebSocket:
    """The small subset of aiohttp.ClientWebSocketResponse used by the client."""

    def __init__(self, service: FakeService) -> None:
        self.service = service
        self.incoming: asyncio.Queue[_FakeMessage] = asyncio.Queue()
        self.closed = False
        self.sent: list[bytes] = []

    async def send_bytes(self, data: bytes) -> None:
        if self.closed:
            raise ConnectionError("socket closed")
        self.sent.append(data)
        await self.service.handle(data, self)

    async def receive(self, timeout: float | None = None) -> _FakeMessage:
        if timeout is None:
            message = await self.incoming.get()
        else:
            message = await asyncio.wait_for(self.incoming.get(), timeout)
        if message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED):
            self.closed = True
        return message

    async def pong(self, data: bytes = b"") -> None:
        return None

    async def close(self) -> None:
        self.closed = True


class FakeSession:
    """Stand-in for aiohttp.ClientSession exposing ws_connect only."""

    def __init__(self, service: FakeService) -> None:
        self.service = service
        self.last_ws: FakeWebSocket | None = None

    async def ws_connect(self, url: str, **kwargs):
        self.service.connections += 1
        self.last_ws = FakeWebSocket(self.service)
        self.service.ws = self.last_ws
        return self.last_ws
