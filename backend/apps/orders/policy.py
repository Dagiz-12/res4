from apps.audit import services as audit
from django.core.exceptions import ValidationError

PAY_FIRST = "pay_first"
PAY_AFTER = "pay_after"
MODES = {PAY_FIRST, PAY_AFTER}
DEFAULTS = {"qr": PAY_FIRST, "waiter": PAY_AFTER, "takeaway": PAY_FIRST}


def payment_mode(branch, channel):
    configured = (branch.settings or {}).get("payment_policy", {})
    mode = configured.get(channel)
    # An unknown stored value falls back to the default instead of breaking sales.
    return mode if mode in MODES else DEFAULTS[channel]


def set_payment_policy(*, branch, channel, mode, actor=None):
    if channel not in DEFAULTS:
        raise ValidationError(f"Unknown channel: {channel!r}.")
    if mode not in MODES:
        raise ValidationError(f"Unknown payment mode: {mode!r}.")
    previous = payment_mode(branch, channel)
    policy = dict((branch.settings or {}).get("payment_policy", {}))
    policy[channel] = mode
    branch.settings = {**(branch.settings or {}), "payment_policy": policy}
    branch.save(update_fields=["settings", "updated_at"])
    if previous != mode:
        audit.record(
            action="payment_policy.changed", actor=actor, branch=branch, obj=branch,
            summary=f"{channel} orders: {previous} to {mode}",
            before={channel: previous}, after={channel: mode},
        )
