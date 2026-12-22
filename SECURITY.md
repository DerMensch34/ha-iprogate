# Security and privacy

This integration talks to a private account using the same web socket and
client protocol as the vendor's browser application.

- Never post your phone number, web access code, cookies, HAR exports, account
  diagnostics, screenshots of the personal cabinet, or `.storage` files in a
  GitHub issue.
- The integration stores the phone number and web access code in the Home
  Assistant config entry. Protect your Home Assistant configuration directory
  and backups accordingly.
- Phone numbers, access codes, device identifiers and object names are omitted
  from integration diagnostics and from this repository.
- If you believe the shared vendor client credentials or the protocol change,
  open an issue without including your own account credentials.

The integration does not bypass authentication, CAPTCHA or MFA. It uses the
same user-facing login data as the web cabinet.
