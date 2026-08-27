"""Runtime patch for firebase-messaging's web push header parsing.

Pure Python on purpose -- no Home Assistant imports -- so that
``scripts/test_fcm_header_fix.py`` can exercise it against real ECE crypto
without a Home Assistant install.

The problem it fixes: ``Crypto-Key`` and ``Encryption`` are ``;``-separated
parameter lists (RFC 8188 2.1, RFC 8291 4) whose order is not fixed, but
firebase-messaging 0.4.5 slices the prefix off by position::

    crypto_key = self._app_data_by_key(msg, "crypto-key")[3:]  # strip dh=
    salt = self._app_data_by_key(msg, "encryption")[5:]  # strip salt=

Ring signs its pushes with VAPID, so ``dh`` now arrives alongside
``p256ecdsa`` and the slice leaves ``; p256ecdsa=...`` attached. Decoding then
raises ``binascii.Error: Incorrect padding``, which escapes
``_handle_data_message``, hits the catch-all in ``_listen`` and terminates the
client for good. The failure lands before the selective ACK, so Google
redelivers the same message on every reconnect and the listener dies seconds
after every restart until the FCM registration is replaced.

Rather than reimplement the decrypt path, this normalises its *input*: the
header lookup hands back a single-parameter header whose positional slice is
correct. Upstream fixes exist as sdb9696/firebase-messaging#37 and #43 but are
unmerged, and the library has had no release since 0.4.5 (2025-05-10).
"""

from __future__ import annotations

import functools
import logging
from importlib.metadata import PackageNotFoundError, version

_LOGGER = logging.getLogger(__name__)

PACKAGE = "firebase-messaging"

#: The version this patch was written against and verified on.
TESTED_VERSION = "0.4.5"

#: Set on the wrappers so repeated setup cannot stack them.
_MARKER = "__fcm_header_fix__"

#: App-data header -> the parameter the library actually wants from it.
_HEADER_PARAMS = {"crypto-key": "dh", "encryption": "salt"}


def _pad(value: str) -> str:
    """Restore the base64url padding the wire format strips."""
    return value + "=" * (-len(value) % 4)


def webpush_param(header: str, name: str) -> str:
    """Return one parameter's padded base64url value from a web push header.

    Looks the parameter up by name, so neither its position nor the presence
    of other parameters (``p256ecdsa`` from VAPID signing) matters. A header
    holding a bare value with no ``name=`` label is accepted as that value.

    Raises:
        ValueError: the header has parameters but not the requested one.
            Callers rely on this being loud rather than silently decoding a
            corrupted key.
    """
    segments = [segment.strip() for segment in header.split(";") if segment.strip()]

    for segment in segments:
        label, separator, value = segment.partition("=")
        # A real "name=value" has content after the '='. In a bare base64url
        # value the only '=' are trailing padding, so value.strip("=") is empty.
        if separator and value.strip("=") and label.strip() == name:
            return _pad(value.strip())

    if len(segments) == 1:
        label, separator, value = segments[0].partition("=")
        if not separator or not value.strip("="):
            return _pad(segments[0])

    msg = f"web push header carries no {name!r} parameter"
    raise ValueError(msg)


def installed_version() -> str:
    """Return the installed firebase-messaging version, or 'unknown'."""
    try:
        return version(PACKAGE)
    except PackageNotFoundError:
        return "unknown"


def apply_patch() -> str:
    """Patch FcmPushClient in place. Returns a one-line summary for the log.

    Idempotent: calling it again reports that the patch is already applied.

    Raises:
        RuntimeError: the library is missing or no longer has the methods this
            patch wraps. Callers should surface that loudly -- an unpatched
            listener fails silently.
    """
    try:
        from firebase_messaging import fcmpushclient  # noqa: PLC0415
    except ImportError as err:  # pragma: no cover - depends on the HA install
        msg = f"{PACKAGE} is not installed; is the Ring integration set up?"
        raise RuntimeError(msg) from err

    client = fcmpushclient.FcmPushClient
    found = installed_version()

    if getattr(client._app_data_by_key, _MARKER, False):  # noqa: SLF001
        return f"{PACKAGE} {found}: header patch already applied"

    for name in ("_app_data_by_key", "_handle_data_message"):
        if not callable(getattr(client, name, None)):
            msg = (
                f"{PACKAGE} {found} has no {name}(); this patch was written for "
                f"{TESTED_VERSION} and must be re-checked against the new internals"
            )
            raise RuntimeError(msg)

    original_lookup = client._app_data_by_key  # noqa: SLF001
    original_handler = client._handle_data_message  # noqa: SLF001

    @functools.wraps(original_lookup)
    def _app_data_by_key(self, p, key, do_not_raise=False):  # noqa: ANN001, ANN202
        raw = original_lookup(self, p, key, do_not_raise)
        param = _HEADER_PARAMS.get(key)
        if not param or not raw:
            return raw
        # Hand back a single-parameter header so the caller's positional
        # slice ([3:] for "dh=", [5:] for "salt=") lands on the right value.
        return f"{param}={webpush_param(raw, param)}"

    @functools.wraps(original_handler)
    def _handle_data_message(self, msg):  # noqa: ANN001, ANN202
        try:
            return original_handler(self, msg)
        except Exception:  # noqa: BLE001 - anything here would kill the listener
            # Returning normally lets the caller acknowledge the message, so the
            # server stops redelivering it. That costs us this one push -- if it
            # was a real doorbell ring, it is lost -- but the alternative is a
            # listener that stays dead for weeks. This ERROR is the signal to
            # alert on; see the README for a ready-made automation.
            _LOGGER.error(
                "Skipped an undecryptable FCM push (persistent_id=%s) and "
                "acknowledged it to keep the listener alive. If this repeats, "
                "re-check the patch against %s %s",
                getattr(msg, "persistent_id", "?"),
                PACKAGE,
                found,
                exc_info=True,
            )
            return None

    setattr(_app_data_by_key, _MARKER, True)
    setattr(_handle_data_message, _MARKER, True)
    client._app_data_by_key = _app_data_by_key  # noqa: SLF001
    client._handle_data_message = _handle_data_message  # noqa: SLF001

    if found != TESTED_VERSION:
        # Patch anyway: both wrappers are no-ops on already-correct input, so
        # double-fixing is harmless, whereas skipping would silently restore
        # the bug on a ring-doorbell bump.
        _LOGGER.warning(
            "Patched %s %s, but this patch was verified against %s. Check "
            "whether the fix landed upstream and this component can be removed",
            PACKAGE,
            found,
            TESTED_VERSION,
        )

    return (
        f"{PACKAGE} {found}: patched web push header parsing "
        f"(multi-parameter Crypto-Key + base64 padding)"
    )
