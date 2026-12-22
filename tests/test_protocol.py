from __future__ import annotations

import pytest
from iprogate import protocol

from tests.fakes import DEVICE_ID, PHONE, make_login_payload, vendor_b64


def test_normalize_phone() -> None:
    assert protocol.normalize_phone("+7 (900) 123-45-67") == "79001234567"
    assert protocol.normalize_phone("8 900 123 45 67") == "79001234567"
    assert protocol.normalize_phone("9001234567") == "79001234567"
    assert protocol.normalize_phone("+380 50 123 45 67") == "380501234567"
    with pytest.raises(ValueError):
        protocol.normalize_phone("12345")


def test_topic_and_payload_are_reversible() -> None:
    topic = "a/0123456789ab"
    wire = protocol.encode_topic(topic)
    assert "+" not in wire and "/" not in wire
    assert protocol.decode_topic(wire) == topic

    encrypted = protocol.encrypt_payload(topic, "PH=79001234567,RC3=T")
    assert encrypted != "PH=79001234567,RC3=T"
    assert protocol.decrypt_payload(topic, encrypted) == "PH=79001234567,RC3=T"


def test_plain_housekeeping_topic_can_still_have_encrypted_payload() -> None:
    packet_bytes = protocol.build_publish(7, "app/0/Online", "1,0,0", encrypt_topic=False)
    packet, consumed = protocol.try_parse_packet(packet_bytes)
    assert consumed == len(packet_bytes)
    assert packet is not None
    decoded = protocol.parse_publish(packet)
    assert decoded.topic == "app/0/Online"
    assert decoded.payload == "1,0,0"
    assert decoded.encrypted_topic is False
    assert decoded.encrypted_payload is True


def test_publish_and_subscribe_packet_roundtrip() -> None:
    raw = protocol.build_publish(42, f"a/{DEVICE_ID}", f"PH={PHONE},RC3=T")
    parsed = protocol.try_parse_packet(raw)
    assert parsed is not None
    packet, consumed = parsed
    assert consumed == len(raw)
    msg = protocol.parse_publish(packet)
    assert msg.topic == f"a/{DEVICE_ID}"
    assert msg.payload == f"PH={PHONE},RC3=T"
    assert raw[0] == 0x32
    assert msg.qos == 1


def test_partial_packet_returns_none() -> None:
    raw = protocol.build_publish(1, f"a/{DEVICE_ID}", "PH=1,RC3=T")
    assert protocol.try_parse_packet(raw[:-1]) is None
    packet, consumed = protocol.try_parse_packet(raw + b"trailing")
    assert consumed == len(raw)
    assert packet.packet_type == protocol.TYPE_PUBLISH


def test_parse_login_response_ignores_empty_slots_and_non_barriers() -> None:
    payload = make_login_payload(
        extra_objects=[
            ("aaaaaaaaaaaa", "Не шлагбаум", "Реле"),
            ("bbbbbbbbbbbb", "Второй шлагбаум", "Gate"),
        ]
    )
    result = protocol.parse_login_response(payload)
    assert result.user_id == PHONE
    assert [gate.device_id for gate in result.gates] == [DEVICE_ID, "bbbbbbbbbbbb"]
    first = result.gates[0]
    assert first.name == "Тестовый шлагбаум"
    assert first.model == "Шлагбаум-4.0"
    assert first.button1_name == "Кнопка №1"
    assert first.button1_enabled is True


@pytest.mark.parametrize(("code", "reason"), [("0", "invalid"), ("2", "invalid"), ("1", "blocked")])
def test_rejected_login(code: str, reason: str) -> None:
    with pytest.raises(protocol.AuthenticationRejected) as err:
        protocol.parse_login_response(f"bgag={code}")
    assert err.value.reason == reason


def test_no_supported_gate() -> None:
    payload = make_login_payload(extra_objects=[], name="Тестовый шлагбаум")
    # Remove the real object by replacing its id with an empty slot while
    # leaving the fields in place.
    payload = payload.replace(DEVICE_ID, "", 1)
    with pytest.raises(protocol.NoGatesError):
        protocol.parse_login_response(payload)


def test_state_payload_parser() -> None:
    payload = 'RC3=W1/3,RC4=0,RC3n="",RC4n="",Dn="VGVzdA==",R1=1'
    fields = protocol.parse_state_payload(payload)
    assert fields["RC3"] == "W1/3"
    assert fields["RC4"] == "0"
    assert fields["RC3n"] == ""
    assert fields["Dn"] == "VGVzdA=="
    assert fields["R1"] == "1"
    assert protocol.parse_state_payload("RC3=T") == {"RC3": "T"}


def test_vendor_b64_helper_is_expected_encoding() -> None:
    encoded = vendor_b64("Шлагбаум-4.0")
    assert encoded
    assert "=" not in encoded
