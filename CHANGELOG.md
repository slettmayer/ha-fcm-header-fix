# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- README: Ring users on Home Assistant 2026.12.3 or later no longer need this
  component. `ring-doorbell` 0.11 fixes the header parsing and isolates
  undecryptable pushes itself; verified with `scripts/test_fcm_header_fix.py`
  against `ring-doorbell` 0.11.1 without this patch, and on a live install.
  Other integrations on `firebase-messaging` 0.4.5 may still benefit (untested).

## [1.0.0] - 2026-08-27

Initial release. Deployed 2026-08-26 and verified end to end on live traffic
(a real doorbell push decrypted through the patched path).

**Correction (2026-08-28):** this entry first said the failure recurs on a
one-to-two week cycle. That was the interval at which the doorbell was noticed
to be dead and the Ring integration reconfigured -- not the crash rate. The
Home Assistant log for this install holds **38** `Incorrect padding` crashes
between 2026-08-03 and 2026-08-24, up to seven in a single day. Zero since the
patch loaded.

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

[Unreleased]: https://github.com/slettmayer/ha-fcm-header-fix/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/slettmayer/ha-fcm-header-fix/releases/tag/v1.0.0
