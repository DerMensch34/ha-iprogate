# Changelog

## 0.1.1 — 2026-12-22

- Removed the diagnostic relay-pulse binary sensor. `R1` is broadcast for any
  request affecting the device, including requests from other clients, so it
  is not a per-request acknowledgement or an opening counter. The integration
  now ignores `R1`/`R2` entirely.
- An unsolicited `RC3=T` state message no longer updates the acknowledgement
  timestamp. Only the response matching this integration's own pending open
  command is used.
- The obsolete `_relay_pulse` entity is removed from the Home Assistant entity
  registry automatically during setup after upgrading from 0.1.0.
- Updated documentation and regression tests.

## 0.1.0 — 2026-12-22

- Initial HACS-compatible custom integration for the IproGate web cabinet.
- Config flow with phone + web access-code authentication and re-auth flow.
- Persistent MQTT-over-WebSocket client with reconnect, keep-alive and automatic
  re-login.
- Open button (`RC3=T`) with device acknowledgement tracking (`RC3=T`).
- Online connectivity sensor (`D/<id>`) and diagnostic relay-pulse sensor
  (`R1`; not a barrier-position sensor).
- Last-command status sensor and privacy-preserving diagnostics.
- Russian and English UI translations.
- Unit tests for protocol, client, config flow and Home Assistant entity setup.
