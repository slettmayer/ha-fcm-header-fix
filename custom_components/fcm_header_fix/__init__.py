"""Keep the Ring doorbell push listener alive.

Applies a runtime patch to firebase-messaging so a VAPID-signed push no longer
terminates the FCM listener permanently. All of the reasoning lives in
``patch.py`` and the project README:
https://github.com/slettmayer/ha-fcm-header-fix

Deliberately a plain YAML-loaded component with no config: it exists only to
run the patch once, as early in startup as possible, before the Ring
integration's listener logs in and Google replays a queued message.
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .patch import apply_patch

DOMAIN = "fcm_header_fix"

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)

_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Patch firebase-messaging, then get out of the way."""
    try:
        # Touches site-packages, so keep the import off the event loop.
        summary = await hass.async_add_executor_job(apply_patch)
    except Exception:
        # Never block startup over this. This ERROR is the signal to alert on
        # -- an unpatched listener fails silently, so being told is the whole
        # point. See the README for a ready-made alerting automation.
        _LOGGER.exception(
            "Could not patch firebase-messaging. Ring doorbell push events will "
            "stop silently the next time a VAPID-signed message arrives"
        )
        return True

    _LOGGER.info("%s", summary)
    return True
