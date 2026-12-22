"""Wire protocol helpers for the IproGate web cabinet.

The cabinet talks MQTT 3.1 over a WebSocket.  MQTT topics and payloads are
encrypted with AES-128-CBC using a scheme inherited from the vendor's Flutter
web client.  This module contains only pure, synchronous helpers: no Home
Assistant and no network code.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from dataclasses import dataclass

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MQTT_HOST = "wss://web-ipro.ru/mqtt"
MQTT_USERNAME = "ipro"
MQTT_PASSWORD = "Bv_u68DbVb1"
MQTT_PROTOCOL = "MQIsdp"
MQTT_PROTOCOL_LEVEL = 3
MQTT_KEEPALIVE = 10

PREFIX = "Alongtimeagoinagalaxyfar,faraway"
_TOPIC_KEY = PREFIX[:16].encode("ascii")
_IV = b"0000000000000000"

TOPIC_LOGIN = "S/serv"
TOPIC_GUEST_ONLINE = "app/0/Online"
TOPIC_ACCOUNT_ONLINE = "A/0"
TOPIC_COMMAND_PREFIX = "a/"
TOPIC_DEVICE_STATE_PREFIX = "d/"
TOPIC_DEVICE_ONLINE_PREFIX = "D/"
TOPIC_SERVICE_STATUS = "R/A1B2C3D4"
TOPIC_DEMO_SUBSCRIPTION = "app/Demo"
COMMAND_OPEN = "RC3=T"
QUERY_FIELDS = "Gph,RC3,RC4,RC3n,RC4n,Dn"


class ProtocolError(Exception):
    """Raised when a packet cannot be parsed safely."""


class AuthenticationRejected(Exception):
    """Raised when the cabinet rejects the phone / access-code pair."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class NoGatesError(Exception):
    """Raised when a successful login response contains no usable barrier."""


@dataclass(frozen=True, slots=True)
class GateInfo:
    """Static information about one barrier returned by the login response."""

    device_id: str
    name: str
    model: str
    role: str
    button1_name: str
    button2_name: str
    button1_enabled: bool = True


@dataclass(frozen=True, slots=True)
class LoginResult:
    """A successful login response."""

    user_id: str
    gates: tuple[GateInfo, ...]


@dataclass(frozen=True, slots=True)
class MQTTPacket:
    """A parsed MQTT control packet."""

    packet_type: int
    flags: int
    body: bytes
    raw_length: int


# ---------------------------------------------------------------------------
# Crypto / topic and payload codec
# ---------------------------------------------------------------------------


def _aes_encrypt(text: str, key: bytes) -> bytes:
    padder = padding.PKCS7(128).padder()
    padded = padder.update(text.encode("utf-8")) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(_IV)).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def _aes_decrypt(ciphertext: bytes, key: bytes) -> str:
    decryptor = Cipher(algorithms.AES(key), modes.CBC(_IV)).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return (unpadder.update(padded) + unpadder.finalize()).decode("utf-8")


def encode_topic(topic: str) -> str:
    """Encrypt an MQTT topic name into the vendor's wire representation."""

    ciphertext = _aes_encrypt(topic, _TOPIC_KEY)
    return base64.b64encode(ciphertext).decode("ascii").replace("+", "-").replace("/", "@")


def decode_topic(wire_topic: str) -> str:
    """Decrypt a wire topic.

    Raises ValueError/binascii.Error when *wire_topic* is a plain topic.
    """

    b64 = wire_topic.replace("-", "+").replace("@", "/")
    return _aes_decrypt(base64.b64decode(b64, validate=True), _TOPIC_KEY)


def _payload_key(topic: str) -> bytes:
    digest = hashlib.md5((PREFIX + topic).encode("utf-8"), usedforsecurity=False).hexdigest()
    return digest[:16].encode("ascii")


def encrypt_payload(topic: str, plaintext: str) -> str:
    """Encrypt an MQTT payload using the key derived from its clear topic."""

    return base64.b64encode(_aes_encrypt(plaintext, _payload_key(topic))).decode("ascii")


def decrypt_payload(topic: str, payload_b64: str) -> str:
    """Decrypt an MQTT payload that was encoded by the web cabinet."""

    endpoint = base64.b64decode(payload_b64.strip(), validate=True)
    return _aes_decrypt(endpoint, _payload_key(topic))


def decode_wire_topic(wire_topic: str) -> tuple[str, bool]:
    """Return ``(clear_topic, encrypted)`` for a received topic.

    A couple of housekeeping topics are sent in clear text by the vendor app;
    state topics are encrypted.  Trying decryption first lets us support both
    without hard-coding an allow-list.
    """

    try:
        return decode_topic(wire_topic), True
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return wire_topic, False


def decode_payload_for_topic(topic: str, payload_b64: str) -> tuple[str, bool]:
    """Decrypt a PUBLISH payload, falling back to the raw value for odd frames."""

    try:
        return decrypt_payload(topic, payload_b64), True
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return payload_b64, False


# ---------------------------------------------------------------------------
# MQTT 3.1 packet helpers
# ---------------------------------------------------------------------------

TYPE_CONNECT = 1
TYPE_CONNACK = 2
TYPE_PUBLISH = 3
TYPE_PUBACK = 4
TYPE_SUBSCRIBE = 8
TYPE_SUBACK = 9
TYPE_PINGREQ = 12
TYPE_PINGRESP = 13
TYPE_DISCONNECT = 14


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        digit = value % 128
        value //= 128
        if value:
            digit |= 0x80
        out.append(digit)
        if not value:
            return bytes(out)


def _utf8(value: str) -> bytes:
    data = value.encode("utf-8")
    return len(data).to_bytes(2, "big") + data


def _read_varint(buf: bytes | bytearray, offset: int) -> tuple[int, int] | None:
    value = 0
    multiplier = 1
    pos = offset
    for _ in range(4):
        if pos >= len(buf):
            return None
        digit = buf[pos]
        pos += 1
        value += (digit & 0x7F) * multiplier
        if not digit & 0x80:
            return value, pos
        multiplier *= 128
    raise ProtocolError("Malformed MQTT remaining length")


def try_parse_packet(buf: bytes | bytearray, offset: int = 0) -> tuple[MQTTPacket, int] | None:
    """Parse one MQTT packet from *buf*.

    Returns ``(packet, bytes_consumed)`` or ``None`` when more bytes are
    required.  The caller is responsible for the read timeout.
    """

    if len(buf) - offset < 2:
        return None
    first = buf[offset]
    parsed = _read_varint(buf, offset + 1)
    if parsed is None:
        return None
    remaining, body_start = parsed
    total = body_start - offset + remaining
    if len(buf) < offset + total:
        return None
    if total > 4 * 1024 * 1024:
        raise ProtocolError("MQTT packet is unreasonably large")
    body = bytes(buf[body_start : offset + total])
    return MQTTPacket(first >> 4, first & 0x0F, body, total), total


def _packet(packet_type: int, body: bytes, flags: int = 0) -> bytes:
    return bytes([(packet_type << 4) | flags]) + _encode_varint(len(body)) + body


def build_connect(client_id: str, keepalive: int = MQTT_KEEPALIVE) -> bytes:
    """Build a clean-session CONNECT packet.

    The vendor app also attaches a Last Will.  The broker does not require it
    for reading state or sending commands, so we deliberately omit it; this
    keeps the framing simple and avoids claiming to represent a phone app.
    """

    flags = 0xC2  # username + password + clean session
    variable = _utf8(MQTT_PROTOCOL) + bytes([MQTT_PROTOCOL_LEVEL, flags]) + keepalive.to_bytes(2, "big")
    payload = _utf8(client_id) + _utf8(MQTT_USERNAME) + _utf8(MQTT_PASSWORD)
    return _packet(TYPE_CONNECT, variable + payload)


def build_subscribe(packet_id: int, topics: list[str]) -> bytes:
    """Build a QoS-1 SUBSCRIBE packet for encrypted topic names."""

    body = packet_id.to_bytes(2, "big")
    for topic in topics:
        body += _utf8(encode_topic(topic)) + b"\x01"
    return _packet(TYPE_SUBSCRIBE, body, flags=0x02)


def build_publish(
    packet_id: int,
    topic: str,
    plaintext: str,
    *,
    qos: int = 1,
    encrypt_topic: bool = True,
) -> bytes:
    """Build an outgoing PUBLISH with the vendor's topic/payload encryption.

    ``encrypt_topic=False`` is used only for the housekeeping
    ``app/<user>/Online`` topic, whose name is plain on the wire while its
    payload is still encrypted with the topic-derived key.
    """

    wire_topic = encode_topic(topic) if encrypt_topic else topic
    body = _utf8(wire_topic)
    if qos:
        body += packet_id.to_bytes(2, "big")
    body += encrypt_payload(topic, plaintext).encode("ascii")
    flags = (qos & 0x03) << 1
    return _packet(TYPE_PUBLISH, body, flags=flags)


def build_puback(packet_id: int) -> bytes:
    return _packet(TYPE_PUBACK, packet_id.to_bytes(2, "big"))


def build_pingreq() -> bytes:
    return _packet(TYPE_PINGREQ, b"")


def build_pingresp() -> bytes:
    return _packet(TYPE_PINGRESP, b"")


def build_disconnect() -> bytes:
    return _packet(TYPE_DISCONNECT, b"")


def _read_utf8(body: bytes, offset: int) -> tuple[str, int]:
    if offset + 2 > len(body):
        raise ProtocolError("Truncated MQTT string length")
    length = int.from_bytes(body[offset : offset + 2], "big")
    start = offset + 2
    end = start + length
    if end > len(body):
        raise ProtocolError("Truncated MQTT string")
    try:
        return body[start:end].decode("utf-8"), end
    except UnicodeDecodeError as err:
        raise ProtocolError("MQTT string is not valid UTF-8") from err


@dataclass(frozen=True, slots=True)
class PublishMessage:
    """A decoded PUBLISH packet."""

    topic: str
    payload: str
    qos: int
    packet_id: int | None
    duplicate: bool
    encrypted_topic: bool
    encrypted_payload: bool


def parse_publish(packet: MQTTPacket) -> PublishMessage:
    """Decode the wire topic and payload of a PUBLISH packet."""

    if packet.packet_type != TYPE_PUBLISH:
        raise ProtocolError("Packet is not PUBLISH")
    qos = (packet.flags >> 1) & 0x03
    wire_topic, pos = _read_utf8(packet.body, 0)
    packet_id: int | None = None
    if qos:
        if pos + 2 > len(packet.body):
            raise ProtocolError("Truncated PUBLISH packet id")
        packet_id = int.from_bytes(packet.body[pos : pos + 2], "big")
        pos += 2
    payload_b64 = packet.body[pos:].decode("ascii", errors="strict")
    topic, encrypted_topic = decode_wire_topic(wire_topic)
    payload, encrypted_payload = decode_payload_for_topic(topic, payload_b64)
    return PublishMessage(
        topic=topic,
        payload=payload,
        qos=qos,
        packet_id=packet_id,
        duplicate=bool(packet.flags & 0x08),
        encrypted_topic=encrypted_topic,
        encrypted_payload=encrypted_payload,
    )


# ---------------------------------------------------------------------------
# IproGate application-level parsing
# ---------------------------------------------------------------------------

_PHONE_RE = re.compile(r"\D+")


def normalize_phone(raw: str) -> str:
    """Normalize a Russian phone number to digits accepted by the cabinet.

    The web client sends the phone as ``79001234567`` (country code included,
    no plus sign).  Ten-digit local input and the common ``8XXXXXXXXXX`` form
    are accepted for convenience.  Other international input is left intact.
    """

    digits = _PHONE_RE.sub("", raw or "")
    if len(digits) == 10:
        digits = "7" + digits
    elif len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    if len(digits) < 10 or len(digits) > 15:
        raise ValueError("Phone number must contain 10 to 15 digits (including country code)")
    return digits


def _decode_field(value: str) -> str:
    """Decode a quoted/base64-ish field used inside the login response."""

    value = value.strip().strip('"')
    if not value:
        return ""
    value = value.replace(":", "=").replace("@", "/").replace("-", "+").replace("_", "/")
    value += "=" * (-len(value) % 4)
    try:
        return base64.b64decode(value, validate=False).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return value


def parse_login_response(payload: str) -> LoginResult:
    """Parse the large ``bgag=...`` response from ``servweb/<phone>``.

    The vendor sends 99 fixed object slots.  Empty IDs (and the literal "0")
    are unused slots.  Data is deliberately limited to the fields needed by
    Home Assistant; the access code echoed by the server is never retained.
    """

    if not payload.startswith("bgag="):
        raise ProtocolError("Unexpected login response")
    fields = payload[len("bgag=") :].split("|")
    if not fields:
        raise ProtocolError("Empty login response")

    if len(fields) < 7:
        code = fields[0].strip()
        if code == "1":
            raise AuthenticationRejected("blocked")
        if code in {"0", "2"}:
            raise AuthenticationRejected("invalid")
        raise ProtocolError("Login was not accepted")

    user_id = fields[0].strip().strip('"')
    gates: list[GateInfo] = []
    for slot in fields[6:]:
        parts = slot.split("/")
        if len(parts) < 10:
            continue
        device_id = parts[0].strip().strip('"')
        if not device_id or device_id == "0":
            continue
        model = _decode_field(parts[1])
        # Only barrier-like objects are exposed.  The cabinet itself uses
        # "Gate" and "Шлагбаум-4.0" for these devices.
        if "gate" not in model.casefold() and "шлагбаум" not in model.casefold():
            continue
        button1_enabled = parts[5].strip() not in {"0", ""}
        gates.append(
            GateInfo(
                device_id=device_id,
                model=model or "Gate",
                role=parts[2].strip(),
                name=_decode_field(parts[3]) or f"Gate {device_id[-4:]}",
                button1_name=_decode_field(parts[8]) or "Кнопка №1",
                button2_name=_decode_field(parts[9]) or "Кнопка №2",
                button1_enabled=button1_enabled,
            )
        )

    if not gates:
        raise NoGatesError("No supported barrier was found in the account")
    return LoginResult(user_id=user_id, gates=tuple(gates))


_STATE_FIELD_RE = re.compile(r'(?:^|,)([A-Za-z0-9_]+)=(?:"([^"]*)"|([^,]*))')


def parse_state_payload(payload: str) -> dict[str, str]:
    """Parse the cabinet's comma-separated ``KEY=value`` state format."""

    result: dict[str, str] = {}
    for match in _STATE_FIELD_RE.finditer(payload):
        result[match.group(1)] = match.group(2) if match.group(2) is not None else match.group(3)
    return result
