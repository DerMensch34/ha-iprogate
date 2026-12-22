# Changelog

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
