# IproGate web protocol — implementation notes

These notes document the subset of the IproGate web cabinet protocol used by
this integration. They were derived from the public Flutter web client and
observed traffic of the owner's account. No account credentials, phone number,
device ID or captured private data are included in this repository.

## Summary

- **Transport:** MQTT 3.1 (`MQIsdp`, protocol level 3) inside a binary
  WebSocket at `wss://web-ipro.ru/mqtt` (subprotocol `mqtt`).
- **Broker credentials:** common web-client credentials `ipro` /
  `Bv_u68DbVb1`, not the user's account credentials. They are embedded in the
  public JS bundle.
- **Account login:** the user's phone and separate web access code are sent
  as an MQTT PUBLISH payload on `S/serv`; the response arrives on
  `servweb/<phone>`.
- **Keep-alive:** client sends `PINGREQ` (observed every 10 s); broker replies
  `PINGRESP`. This integration sends every 5 s and treats 25 s without any
  packet as a dead connection.
- **Device IDs** in examples below are placeholders (`0123456789ab`).

## Byte-level codec

The Flutter client uses AES-128-CBC with PKCS#7 padding, a **fixed IV equal to
the ASCII string `0000000000000000`**, and:

| Purpose | Key | Output on the wire |
|---|---|---|
| Topic name | ASCII `Alongtimeagoinag` (first 16 chars of the 32-char prefix) | Base64(AES(topic)), then `+` → `-`, `/` → `@` |
| Payload | First 16 hex chars of `MD5("Alongtimeagoinagalaxyfar,faraway" + clear_topic)` encoded as ASCII | Standard Base64(AES(payload)) |

The clear topic string for payload key derivation includes no added prefix
beyond `Alongtimeagoinagalaxyfar,faraway`. Topic encryption uses the same fixed
IV. Padding is standard PKCS#7 (block size 16).

Two housekeeping topics are sent as **clear-text topic names** while their
payload is still encrypted with the key derived from the clear name:

- `app/<user>/Online` (`app/0/Online` before login)
- `app/Demo`

All topics used for the actual gate flow (`S/serv`, `servweb/...`, `a/...`,
`d/...`, `D/...`, `p/...`, `servreg/...`, `R/A1B2C3D4`) are encrypted.

## MQTT connection

The web client:

1. opens a binary WebSocket with subprotocol `mqtt`;
2. sends MQTT 3.1 CONNECT;
3. waits for CONNACK with return code `0`;
4. sends several SUBSCRIBE / PUBLISH frames (see below).

The web app's CONNECT also attaches a Last Will. The integration omits the Will
and uses `clean session = 1`, username/password auth, keep-alive 10. The broker
accepts this; our client was verified against the live service.

The integration generates a fresh client ID of the form `Mqtt:G` + 31 hex
characters on each connection.

## Login flow

A working web sequence, simplified to the relevant frames:

1. Subscribe `servreg/<client-suffix>` and `R/A1B2C3D4` (service diagnostics,
   not required for parsing gate state).
2. Publish guest presence:
   - `app/0/Online` — plaintext topic, encrypted payload `1,0,0`;
   - `A/0` — encrypted topic and payload `1,0,0`.
3. Subscribe `servweb/<phone>`.
4. Publish to `S/serv`, encrypted topic and encrypted payload:

   ```text
   bgag=<phone>|<web_access_code>
   ```

5. The broker sends a large (about 18 KB) PUBLISH on `servweb/<phone>`:

   ```text
   bgag=<user_id>|<echoed_code>|"..."|...|<object slot 1>|...|<object slot 99>
   ```

   The code value echoed by the server is discarded and never stored in the
   integration's runtime state. The first six `|`-separated fields are account
   settings; object slots start at field index 6. Each slot is `/`-separated:

   ```text
   device_id / type / role / name / rc3_function / rc3_enabled /
   rc4_function / rc4_enabled / rc3_name / rc4_name
   ```

   Text values (type, name, function, labels) are Base64 with `:` for `=` and
   `@` for `/`. Empty device IDs are unused slots. In a real account with one
   barrier, slot 1 had `type = Шлагбаум-4.0` (English model may be `Gate`), all
   other IDs were empty. The integration keeps only barrier-like models and
   ignores placeholder slots.

   The actual payload of field 2 and numeric user ID are not needed by the
   integration; only `<user_id>` (the returned phone) and the object slots are
   used.

6. After successful login, subscribe:
   - `p/<user_id>`
   - `D/<device_id>` — online/offline
   - `d/<device_id>` — state/configuration
7. Publish a state query to `a/<device_id>`:

   ```text
   PH=<user_id>,Gph,RC3,RC4,RC3n,RC4n,Dn
   ```

A fresh login can take several seconds because of the ~18 KB response. Invalid
login replies observed in the client code are `bgag=0` or `bgag=2` (rejected)
and `bgag=1` (blocked). Any other unexpected reply is treated as a protocol
error. The exact meanings of `0` and `2` are from the web client's state
strings; both are treated as invalid credentials by the integration.

## Device messages

### Online (`D/<device_id>`)

Encrypted PUBLISH with payload `1` (online) or `0` (offline). This is the only
device-presence signal in the protocol. The web client maps the raw `D/...`
topic to its internal `dev/.../Online` name; no such rewriting is needed when
using the broker directly.

### State (`d/<device_id>`)

Encrypted PUBLISH, comma-separated key/value pairs. Values may be quoted.

Initial query response example (with base64 name abbreviated):

```text
RC3=W1/3,RC4=0,RC3n="",RC4n="",Dn="0KjQu9Cw0LPQsdCw0YPQvCDQstGK0LXQt9C0"
```

- `RC3`/`RC4` describe what the first/second button is wired to. They are
  **configuration**, not a command acknowledgement.
- `RC3n`/`RC4n` are optional custom button labels.
- `Dn` is the Base64-encoded object name. The web client updates the displayed
  name from it; this integration uses the name from login response.
- `R1`/`R2` are relay output states (`0`/`1`). For the observed barrier
  (`type = Шлагбаум-4.0`) the first button is wired to relay 1. After pressing
  Button 1, the device reports `RC3=T`, then `R1=1`, then `R1=0`. `R1` is the
  momentary relay output; it is not a barrier-position sensor.
- **Important:** field testing after v0.1.0 was installed on Home Assistant
  2026.12 showed that `R1=1`/`R1=0` events are broadcast for requests from any
  client of the device, not only for this integration's button press. The
  device state topic is shared, so `R1` cannot be attributed to a particular
  user, used as an acknowledgement, or counted as "my openings". Version
  0.1.1 ignores `R1`/`R2` completely and does not expose a relay entity.

There is **no** field in the login response, state message, or topic schema
that reports the physical position of the boom. The cabinet's success dialog
(`Команда выполнена`) is a local reaction to receiving `RC3` after a pending
command; it is not a position reading. The integration therefore never exposes
`opened`/`closed` or a `cover` entity.

### Command (`a/<device_id>`)

Encrypted PUBLISH with payload prefixed by the account user ID:

```text
PH=<user_id>,RC3=T
```

The web client uses the same topic for state queries and other settings; only
`RC3=T` is used here. Broker receipt is a PUBACK with the packet id of the
outgoing PUBLISH. Device acknowledgement is a separate PUBLISH on
`d/<device_id>` with payload `RC3=T`. Because the state topic is shared, the
integration accepts `RC3=T` only while it has a matching pending command of
its own. Unsolicited `RC3=T` and all `R1`/`R2` messages are ignored.

### Timings from the live verification

One real verification through this repository's client produced:

- PUBLISH `PH=<user_id>,RC3=T` sent at the chosen press time;
- device `d/<id>` message `RC3=T` arrived 1.03 s after send;
- `R1=1` arrived in the same batch of messages;
- `R1=0` arrived about 2.94 s after the acknowledgement.

The web client's recorded run showed the same sequence (`RC3=T` → `R1=1` →
`R1=0`, with the relay active for about 3.7 s). These timings only describe the
observed test; they do not make `R1` attributable to this integration. The
exact pulse duration is device configuration and must not be treated as a
fixed open time.

## Reconnect behaviour

The web app keeps an existing authenticated session when it reconnects: it
subscribes and publishes its presence using the remembered user ID without
re-sending the login payload. This integration instead keeps the user's phone
and web access code and performs the full login again after every disconnect.
This makes recovery independent of in-memory browser state. Reconnect backoff
is 1, 2, 4, …, 60 seconds.

The browser app was observed to disconnect when it lost visibility/focus; the
integration's persistent background session is independent of the browser and
keeps its MQTT keep-alive running.

## Integration mapping

| Home Assistant | Protocol |
|---|---|
| `button.*_open_barrier` press | PUBLISH `a/<id>` `PH=<user_id>,RC3=T`, await `d/<id>` `RC3=T`, max 15 s |
| `binary_sensor.*_online` | `D/<id>` payload `1`/`0` |
| `sensor.*_last_open_command` | `idle` → `sending` → `acknowledged` / `timeout` / `failed` |

KNOWN GAPS / cautions:

- Only Button 1 (`RC3=T`) is exposed.
- No physical-position feedback exists to expose.
- `R1`/`R2` are global broadcasts, not per-request feedback; no relay entity
  or opening counter is exposed.
- The protocol is reverse engineered and unversioned; fields or endpoints may
  change.
- The shared broker credentials and obfuscation are not a substitute for
  authentication; the user's phone/code are the actual account secret.
- The password echo in the login response is deliberately ignored and never
  logged or persisted by integration code.
