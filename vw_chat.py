"""The ``/vaultwarden`` chat command: status, reload, lock.

There is deliberately no ``unlock`` here.  A chat message cannot be deleted
by the plugin, so a master password typed into chat would stay in the
platform's history.  Unlocking happens on the host (``hermes vaultwarden
unlock``) or through Hermes' own masked prompt.  Replies name variables,
never values or tokens.
"""

from __future__ import annotations

from hermes_cli.config import load_config
from hermes_constants import get_hermes_home

try:
    from . import vw_apply, vw_source as vw
except ImportError:  # loaded outside the plugin package (tests, direct import)
    import vw_apply
    import vw_source as vw

_USAGE = "Usage: /vaultwarden status | reload | lock"
_UNLOCK_HINT = "Unlock on the host with `hermes vaultwarden unlock`."


def _names(names) -> str:
    return ", ".join(sorted(names)) if names else "none"


def handle(raw_args: str = "") -> str:
    parts = (raw_args or "").split(None, 1)
    action = parts[0].lower() if parts else "status"
    if action == "unlock":
        return (
            "Not from chat: a password typed here stays in the chat history. "
            + _UNLOCK_HINT
        )
    if action not in ("status", "reload", "lock"):
        return _USAGE
    secrets_cfg = load_config().get("secrets") or {}
    cfg = secrets_cfg.get("vaultwarden") or {}
    home = get_hermes_home()
    if action == "lock":
        _removed, unset = vw.lock(cfg, home)
        return f"Locked. Unset {len(unset)} variable(s): {_names(unset)}."
    if not cfg.get("enabled"):
        return "Vaultwarden is disabled (secrets.vaultwarden.enabled is false)."
    auto = bool(cfg.get("auto_unlock"))
    locked = not auto and not vw.interactive_session(cfg, home)
    if action == "status":
        mode = "auto-unlock (opt-in)" if auto else "user-driven unlock"
        return f"Vaultwarden: {'locked' if locked else 'unlocked'}; mode: {mode}."
    if locked:
        return "The vault is locked. " + _UNLOCK_HINT
    try:
        staged = vw_apply.stage(secrets_cfg, cfg, home)
    except vw_apply.StageError as exc:
        return f"Reload failed: {exc}"
    exported = vw_apply.commit(staged)
    return f"Reloaded. Exported {len(exported)} variable(s): {_names(exported)}."
