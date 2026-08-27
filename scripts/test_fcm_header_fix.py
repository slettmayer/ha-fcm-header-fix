#!/usr/bin/env python3
"""Standalone check for the fcm_header_fix custom component.

Reproduces the crash that silently kills the Ring doorbell push listener and
proves the patch fixes it, using real ECE crypto rather than mocks.

Background: Ring signs pushes with VAPID, so the ``Crypto-Key`` app-data
header arrives as a two-parameter list (``dh=...; p256ecdsa=...``).
firebase-messaging 0.4.5 slices the prefix off *by position* and base64-decodes
the rest, which raises ``binascii.Error: Incorrect padding``. That exception
escapes ``_handle_data_message``, reaches the catch-all in ``_listen`` and
terminates the client permanently. Because it fails before the selective ACK,
Google redelivers the same message on every reconnect, so the listener dies
seconds after every restart until the FCM registration is replaced.

There is deliberately no CI here, so this is a one-off check you run by hand.
Use a venv holding the same library version Home Assistant ships:

    python3 -m venv /tmp/fcm-venv
    /tmp/fcm-venv/bin/pip install "firebase-messaging==0.4.5" http-ece \
        cryptography protobuf
    /tmp/fcm-venv/bin/python scripts/test_fcm_header_fix.py

Exits non-zero if any case fails. See https://github.com/slettmayer/ha-fcm-header-fix for the full write-up.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from base64 import urlsafe_b64encode
from pathlib import Path
from typing import Any

import http_ece
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from firebase_messaging import FcmPushClient, FcmRegisterConfig
from firebase_messaging.proto.mcs_pb2 import DataMessageStanza

PATCH_MODULE = (
    Path(__file__).resolve().parent.parent
    / "custom_components"
    / "fcm_header_fix"
    / "patch.py"
)

APP_ID = "test-app-id"
PAYLOAD = b'{"data": {"gcmData": "{}"}}'


def _b64(raw: bytes, *, pad: bool = True) -> str:
    """Encode as base64url, optionally stripping the trailing '=' padding.

    Both shapes occur in the wild for the same field: a single-parameter
    ``dh`` arrives padded (88 chars), while the VAPID two-parameter form
    arrives unpadded (87). ``salt`` is always padded (24).
    """
    encoded = urlsafe_b64encode(raw).decode("ascii")
    return encoded if pad else encoded.rstrip("=")


def _build_client() -> tuple[FcmPushClient, list[Any], bytes, bytes]:
    """Return a client wired to a real keypair, plus its captured callbacks."""
    received: list[Any] = []
    receiver_key = ec.generate_private_key(ec.SECP256R1())
    auth_secret = os.urandom(16)

    credentials = {
        "gcm": {"app_id": APP_ID, "android_id": "1", "security_token": "1"},
        "keys": {
            # The library pads these two itself, so store them unpadded.
            "private": _b64(
                receiver_key.private_bytes(
                    Encoding.DER, PrivateFormat.PKCS8, NoEncryption()
                ),
                pad=False,
            ),
            "secret": _b64(auth_secret, pad=False),
        },
    }
    client = FcmPushClient(
        lambda data, persistent_id, obj: received.append(data),
        FcmRegisterConfig("p", "a", "k", "s"),
        credentials,
    )
    receiver_public = receiver_key.public_key().public_bytes(
        Encoding.X962, PublicFormat.UncompressedPoint
    )
    return client, received, receiver_public, auth_secret


def _encrypt(receiver_public: bytes, auth_secret: bytes) -> tuple[bytes, bytes, bytes]:
    """Encrypt PAYLOAD as a web push sender would.

    Returns (body, sender_public_point, salt) as raw bytes, so each case can
    choose the base64 encoding it wants to put on the wire.
    """
    sender_key = ec.generate_private_key(ec.SECP256R1())
    salt = os.urandom(16)
    body = http_ece.encrypt(
        PAYLOAD,
        salt=salt,
        private_key=sender_key,
        dh=receiver_public,
        auth_secret=auth_secret,
        version="aesgcm",
    )
    sender_public = sender_key.public_key().public_bytes(
        Encoding.X962, PublicFormat.UncompressedPoint
    )
    return body, sender_public, salt


def _stanza(body: bytes, crypto_key: str, encryption: str) -> DataMessageStanza:
    msg = DataMessageStanza()
    msg.persistent_id = "test-persistent-id"
    msg.raw_data = body
    msg.app_data.add(key="crypto-key", value=crypto_key)
    msg.app_data.add(key="encryption", value=encryption)
    msg.app_data.add(key="subtype", value=APP_ID)
    return msg


def _vapid_noise() -> str:
    """A p256ecdsa parameter of the shape Ring's VAPID signing adds."""
    return _b64(
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(Encoding.X962, PublicFormat.UncompressedPoint),
        pad=False,
    )


# Header shapes as captured on the wire. See the README for the evidence.
# A working ding carries dh alone and padded (88 chars); the VAPID form
# carries dh unpadded (87) next to p256ecdsa. salt is always padded (24).
def shape_plain(dh: bytes, salt: bytes) -> tuple[str, str]:
    return f"dh={_b64(dh)}", f"salt={_b64(salt)}"


def shape_vapid(dh: bytes, salt: bytes) -> tuple[str, str]:
    return (
        f"dh={_b64(dh, pad=False)}; p256ecdsa={_vapid_noise()}",
        f"salt={_b64(salt)}",
    )


def shape_vapid_padded(dh: bytes, salt: bytes) -> tuple[str, str]:
    """Same two parameters, but with dh padded -- order/padding must not matter."""
    return f"p256ecdsa={_vapid_noise()}; dh={_b64(dh)}", f"salt={_b64(salt)}"


def shape_no_dh(dh: bytes, salt: bytes) -> tuple[str, str]:
    """A header that has parameters but not the one we need."""
    return f"p256ecdsa={_vapid_noise()}", f"salt={_b64(salt)}"


def _run(shape: Any) -> tuple[bool, str]:
    """Feed one header shape through _handle_data_message.

    Returns (payload_delivered, exception_name_or_empty).
    """
    client, received, receiver_public, auth_secret = _build_client()
    body, dh, salt = _encrypt(receiver_public, auth_secret)
    crypto_key, encryption = shape(dh, salt)
    msg = _stanza(body, crypto_key, encryption)
    try:
        client._handle_data_message(msg)  # noqa: SLF001
    except Exception as err:  # noqa: BLE001 - the point is to see what escapes
        return bool(received), type(err).__name__
    return bool(received), ""


def main() -> int:
    failures: list[str] = []

    def check(label: str, condition: bool, detail: str) -> None:
        status = "PASS" if condition else "FAIL"
        print(f"  [{status}] {label}: {detail}")
        if not condition:
            failures.append(label)

    print("Phase A - baseline: unpatched firebase-messaging must reproduce the bug")
    delivered, error = _run(shape_vapid)
    check(
        "VAPID header crashes unpatched",
        not delivered and error != "",
        f"delivered={delivered} raised={error or 'nothing'}",
    )
    delivered, error = _run(shape_plain)
    check(
        "single-parameter header works unpatched",
        delivered and error == "",
        f"delivered={delivered} raised={error or 'nothing'}",
    )

    print("\nPhase B - patched: apply the component's patch and retest")
    if not PATCH_MODULE.exists():
        check("patch module present", False, f"missing {PATCH_MODULE}")
        return _report(failures)

    spec = importlib.util.spec_from_file_location("fcm_header_patch", PATCH_MODULE)
    assert spec and spec.loader
    patch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(patch)
    print(f"  {patch.apply_patch()}")

    for label, shape in (
        ("VAPID header decrypts once patched", shape_vapid),
        ("single-parameter header still works", shape_plain),
        ("parameter order and padding do not matter", shape_vapid_padded),
    ):
        delivered, error = _run(shape)
        check(
            label,
            delivered and error == "",
            f"delivered={delivered} raised={error or 'nothing'}",
        )

    delivered, error = _run(shape_no_dh)
    check(
        "missing dh parameter does not escape",
        not delivered and error == "",
        f"delivered={delivered} raised={error or 'nothing'}",
    )
    check(
        "patch is idempotent",
        "already" in patch.apply_patch().lower(),
        patch.apply_patch(),
    )

    return _report(failures)


def _report(failures: list[str]) -> int:
    print()
    if failures:
        print(f"FAILED ({len(failures)}): {', '.join(failures)}")
        return 1
    print("All cases passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
