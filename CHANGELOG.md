# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-08-27

Initial release. Running in production since 2026-08-26.

### Added

- Runtime patch for `firebase-messaging` web push header parsing: `Crypto-Key`
  and `Encryption` parameters are now looked up **by name** instead of by
  position, so a VAPID-signed push (`dh=...; p256ecdsa=...`) no longer crashes
  the FCM listener. Missing base64url padding is restored.
- Isolation wrapper around `FcmPushClient._handle_data_message`: any remaining
  decode failure is logged at ERROR and acknowledged instead of propagating,
  so one bad message can no longer terminate the listener permanently.
- Idempotency marker, so repeated setup cannot stack the wrappers.
- Version guard: the patch still applies on a `firebase-messaging` other than
  the tested 0.4.5, but logs a WARNING asking you to re-check it.
- `scripts/test_fcm_header_fix.py`, a standalone red/green check against real
  ECE crypto (no mocks).

[1.0.0]: https://github.com/slettmayer/ha-fcm-header-fix/releases/tag/v1.0.0
