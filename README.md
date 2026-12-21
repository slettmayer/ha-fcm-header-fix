# FCM Header Fix

> [!IMPORTANT]
> **Ring users: you no longer need this on Home Assistant 2026.12.3 or later.**
> That release ships `ring-doorbell` 0.11, whose own `RingFcmPushClient` parses
> the Web Push headers by name and skips (and acknowledges) any push it cannot
> handle, and whose listener restarts a stopped push client by itself. If Ring
> is your only integration built on `firebase-messaging`, remove this component
> and its `fcm_header_fix:` line from `configuration.yaml`, then restart.
> Running it alongside `ring-doorbell` 0.11 is harmless (tested), just
> redundant.
>
> `firebase-messaging` itself is still unfixed at 0.4.5, and this component
> patches it for every integration that uses it. If you also run another one
> (Fermax Blue, Elektronny Gorod), keep it: removing it takes the fix away from
> those too. That use has not been tested, and this repository is no longer
> actively maintained.

A Home Assistant custom component that keeps the **Ring doorbell push listener**
from dying permanently.

It patches one parsing bug in [`firebase-messaging`][fm], the library
`ring-doorbell` uses to receive Firebase Cloud Messaging pushes. The same bug
affects anything else built on that library (Fermax Blue, Elektronny Gorod).

## Read this first: this is a workaround, not a fix

This component monkey-patches a **private method** of a third-party library at
runtime. That is a deliberate trade-off, not good practice — the real fix
belongs upstream, and two pull requests for it already exist:

- [sdb9696/firebase-messaging#43][pr43] — select header parameters by name
  (the same approach this component takes)
- [sdb9696/firebase-messaging#37][pr37] — harden encrypted payload decoding

**Remove this component when both of those land and Home Assistant ships the
release containing them.** Until then, `firebase-messaging` has had no release
since 0.4.5 (2025-05-10), so there is nothing to wait for passively.

## Do you have this bug?

The symptom is a doorbell that silently stops firing. Specifically:

- Ring push events (`event.*_ding`) stop arriving, while everything else about
  the Ring integration — cameras, battery, history — keeps working, because
  those are polled.
- Reloading the Ring config entry does **not** help. Neither does restarting
  Home Assistant: the listener dies again within seconds.
- Only a **reconfigure or reauth** of the Ring integration brings it back, and
  then only for days or weeks.
- Your log contains this, once, at the moment it broke:

  ```text
  ERROR (Thread-N) [firebase_messaging.fcmpushclient] Unknown error: Incorrect padding, shutting down FcmPushClient
  ```

If that matches, this component fixes it. If your Ring integration is failing
in some other way, it will not.

## Install

### 1. Add the repository to HACS

HACS → **⋮** → **Custom repositories** → add
`https://github.com/slettmayer/ha-fcm-header-fix`, category **Integration**.
Then install **FCM Header Fix**.

Or copy `custom_components/fcm_header_fix/` into your `config/custom_components/`
by hand.

### 2. Enable it in `configuration.yaml`

> [!IMPORTANT]
> HACS only copies the files. Without this line the component is never loaded
> and **nothing will look wrong** — the doorbell just keeps breaking.

```yaml
fcm_header_fix:
```

There are no options. This is intentionally a plain YAML component rather than
a config-flow integration, because YAML components are set up *before* config
entries — which is what guarantees the patch is in place before the Ring
integration logs in and Google replays the queued message that kills it.

### 3. Restart Home Assistant

> [!IMPORTANT]
> A **full restart** is required. "Reload all YAML configuration" does not load
> a new integration, and it will not apply the patch.

## Verify it worked

The component logs one line at INFO on every startup. Raise its log level so
you can see it:

```yaml
logger:
  default: warning
  logs:
    custom_components.fcm_header_fix: info
```

After a restart you should find:

```text
INFO [custom_components.fcm_header_fix] firebase-messaging 0.4.5: patched web push header parsing (multi-parameter Crypto-Key + base64 padding)
```

If instead you see an `ERROR` from `custom_components.fcm_header_fix`, the
patch did **not** apply and you are unprotected — see
[Compatibility](#compatibility) below.

Note that this line only proves the patch is *installed*. It is exercised the
next time an encrypted push actually arrives, so the real confirmation is a
doorbell press that still works a few weeks later.

## Optional: get told when it fails anyway

Because every failure mode here is silent, an alert is worth more than the
patch. But **do not alert on the logger name alone.**

`firebase_messaging.fcmpushclient` emits **ten** distinct ERROR messages and
only **four** mean the listener is actually gone. The rest are retried or
self-healed — most commonly `Unexpected exception during read`, which
increments a connection counter, calls `_reset()` to reconnect, and is cleared
by the next successfully handled message (even a heartbeat ack). Alerting on
the logger sends you to reconfigure Ring for a hiccup that fixed itself, and a
reconfigure adds an entry to your Authorized Client Devices every time.

The four terminal messages in 0.4.5:

| `fcmpushclient.py` | Message | What it means |
| --- | --- | --- |
| `:726` | `Unknown error: ..., shutting down FcmPushClient` | The queue holds a message that cannot be decrypted. Survives every reload **and** restart — this is the one that needs reauth |
| `:578` | `Shutting down push receiver due to N sequential errors of type ...` | Terminated after 3 sequential errors. Restart first |
| `:240` | `Unable to connect to MCS endpoint after N tries, shutting down` | Reconnect retries exhausted. Restart first |
| `:761` | `Unexpected error running FcmPushClient` | Never started. Note this one does **not** say "shutting down" |

Three of the four contain `shutting down` and no survivable message does
(`:670` says "aborting"), so that substring plus an explicit clause for `:761`
is a reliable discriminator.

Dropping the transient errors costs you nothing: the library counts three
sequential ones and emits `:578` itself, so the **escalation** alerts.

> [!WARNING]
> `system_log_event` is **not fired by default**. Without the `system_log`
> block below, the automation loads, sits there enabled, and never triggers.
> That key also needs a full restart.

```yaml
system_log:
  fire_event: true

automation:
  - alias: Ring Push Listener Failure
    mode: single
    triggers:
      - trigger: event
        event_type: system_log_event
        event_data:
          level: ERROR
          name: firebase_messaging.fcmpushclient
        id: library_error
      - trigger: event
        event_type: system_log_event
        event_data:
          level: ERROR
          name: custom_components.fcm_header_fix
        id: patch_failed
    variables:
      # system_log_event sends `message` as a list of strings.
      detail: >-
        {% set message = trigger.event.data.message | default([], true) %}{{
        message if message is string else message | join(' ') }}
      terminal: >-
        {{ 'shutting down' in (detail | lower) or 'unexpected error running
        fcmpushclient' in (detail | lower) }}
      poisoned: "{{ 'shutting down fcmpushclient' in (detail | lower) }}"
    conditions:
      # Classify here, NOT in the actions: a `stop:` in the actions would still
      # stamp last_triggered, so a transient would consume any throttle window
      # you add and mute a real failure.
      - condition: or
        conditions:
          - condition: trigger
            id: patch_failed
          - condition: template
            value_template: "{{ terminal }}"
    actions:
      - action: persistent_notification.create
        data:
          title: >-
            {% if trigger.id == 'patch_failed' %}Doorbell push patch failed{%
            elif poisoned %}Doorbell push listener died{% else %}Doorbell push
            listener stopped{% endif %}
          message: >-
            {{ detail | truncate(300) }} -- {% if trigger.id == 'patch_failed'
            %}the patch did not apply, so the listener is unprotected and will
            die on the next VAPID-signed push. Reconfiguring Ring will NOT
            help; fix the install and restart.{% elif poisoned %}the FCM queue
            holds a message that cannot be decrypted, so the doorbell stays
            dead through any number of reloads and restarts. Reauth
            (preferred -- it adds no authorized device) or reconfigure the Ring
            integration.{% else %}the listener terminated on connection errors,
            with no poisoned message involved. Restart Home Assistant first;
            only reconfigure Ring if it comes back.{% endif %}
```

If you also want to know about a single push that was skipped but *did not*
kill the listener (recoverable, no action needed), trigger a second automation
on `name: custom_components.fcm_header_fix.patch`. Keep it separate: matching
on `name` is exact, and a recoverable skip should not consume the throttle
window of the alert that means "your doorbell is dead".

**Testing it.** `system_log.write` goes through the same handler, so it
exercises the whole chain. Fire the transient case first and confirm it stays
quiet:

```yaml
action: system_log.write
data:
  logger: firebase_messaging.fcmpushclient
  level: error
  message: "test: Unexpected exception during read"
```

Expect a **new trace that stops at the classifier condition** and an
**unchanged `last_triggered`**. The trace is the trap: a matching event starts
a run and records a trace even when a condition blocks it, so "a trace
appeared" does not mean the alert fired. `last_triggered` only moves once the
action block is reached, which is what makes it the signal to check. Then swap
the message for `shutting down FcmPushClient` and confirm it does fire.

Consider excluding these events from your database — they carry a full
traceback and a per-occurrence timestamp, so nothing deduplicates them:

```yaml
recorder:
  exclude:
    event_types:
      - system_log_event
```

## What actually goes wrong

`Crypto-Key` and `Encryption` are `;`-separated **parameter lists** whose order
is not fixed ([RFC 8188 §2.1][rfc8188], [RFC 8291 §4][rfc8291]).
`firebase-messaging` 0.4.5 strips the prefix off by **position**:

```python
crypto_key = self._app_data_by_key(msg, "crypto-key")[3:]   # strip "dh="
salt = self._app_data_by_key(msg, "encryption")[5:]         # strip "salt="
```

Ring signs its pushes with VAPID, so `dh` arrives next to `p256ecdsa`:

```text
Crypto-Key: dh=BEm...; p256ecdsa=BKx...
```

The `[3:]` slice therefore leaves `; p256ecdsa=BKx...` attached to the key, and
base64-decoding it raises `binascii.Error: Incorrect padding`.

That is the cheap part. The expensive part is what the exception does:

1. It escapes `_handle_data_message`.
2. It reaches the catch-all in `_listen`, which shuts the client down **for
   good** — no reconnect, no retry.
3. The crash happens *before* the selective ACK, so as far as Google is
   concerned the message was never delivered.
4. On the next login, the same message is redelivered from the RMQ2 queue.
5. It crashes the listener again, within seconds.

Step 4 is why reloading cannot help: the poison is in the server-side queue,
not in Home Assistant. Only replacing the FCM registration — a **reconfigure or
reauth** of the Ring integration — clears it. Prefer **reauth**: reconfigure
adds another entry to your
[Authorized Client Devices](https://account.ring.com/account/control-center/authorized-devices)
every time.

### What this component does

Two wrappers on `FcmPushClient`:

1. **`_app_data_by_key`** — looks the wanted parameter up by name and hands
   back a single-parameter header, so the library's own positional slice lands
   on the right value. Missing base64url padding is restored. This normalises
   the *input* to the decrypt path rather than reimplementing it, which keeps
   the patch small and version-tolerant.
2. **`_handle_data_message`** — catches anything that still escapes, logs it at
   ERROR, and returns normally.

Wrapper 2 is the part to understand before you install this. Returning normally
means the caller **acknowledges** the message, so the server stops redelivering
it. If that message was a real doorbell ring, **it is lost**. The alternative is
the current behaviour: a listener that stays dead for weeks. One dropped ring
beats a month of them.

## Testing

`scripts/test_fcm_header_fix.py` is a standalone red/green check that builds
real ECE-encrypted payloads with real ECDH keys — no mocks, no Home Assistant
install. Phase A asserts the unpatched library reproduces the crash; Phase B
asserts the patch fixes it, in both header orders, padded and unpadded.

```bash
python3 -m venv /tmp/fcm-venv
/tmp/fcm-venv/bin/pip install "firebase-messaging==0.4.5" http-ece cryptography protobuf
/tmp/fcm-venv/bin/python scripts/test_fcm_header_fix.py
```

Re-run it after any `ring-doorbell` or `firebase-messaging` bump, pinning the
version Home Assistant now ships. There is deliberately no CI here.

## Compatibility

Verified against **`firebase-messaging` 0.4.5** on Home Assistant 2026.8.

The patch still applies on other versions and logs a WARNING telling you to
re-check it. It fails closed only if the private methods it wraps no longer
exist, in which case it logs an ERROR and leaves Home Assistant running
unpatched. It never blocks startup.

Both wrappers are no-ops on already-correct input, so if the upstream fix lands
while this is still installed, nothing breaks — you just no longer need it.

## Credits

The root cause was found and reported independently by several people. Credit
where it is due:

- [@gentslava][pr43] for PR #43, which fixes this the same way
- [@MultivitaminJuice][pr37] for PR #37
- [@flipAt46][issue44] for issue #44, which documents the wire format that made
  the padding behaviour clear

[fm]: https://github.com/sdb9696/firebase-messaging
[pr37]: https://github.com/sdb9696/firebase-messaging/pull/37
[pr43]: https://github.com/sdb9696/firebase-messaging/pull/43
[issue44]: https://github.com/sdb9696/firebase-messaging/issues/44
[rfc8188]: https://www.rfc-editor.org/rfc/rfc8188#section-2.1
[rfc8291]: https://www.rfc-editor.org/rfc/rfc8291#section-4

## License

MIT — see [LICENSE](LICENSE).
