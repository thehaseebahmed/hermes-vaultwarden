"""The ``/vaultwarden`` chat command: status, reload, lock.

There is deliberately no ``unlock`` here.  A chat message cannot be deleted
by the plugin, so a master password typed into chat would stay in the
platform's history.  Unlocking happens on the host (``hermes vaultwarden
unlock``) or through Hermes' own masked prompt.  Replies name variables,
never values or tokens.
"""

from __future__ import annotations

import os

from hermes_cli.config import load_config
from hermes_constants import get_hermes_home

try:
    from . import vw_apply, vw_session, vw_source as vw
except ImportError:  # loaded outside the plugin package (tests, direct import)
    import vw_apply
    import vw_session
    import vw_source as vw

_USAGE = "Usage: /vaultwarden status | reload | lock"
_UNLOCK_HINT = "Unlock on the host with `hermes vaultwarden unlock`."


def _vw_cfg() -> dict:
    return ((load_config().get("secrets") or {}).get("vaultwarden")) or {}


def _names(names) -> str:
    return ", ".join(sorted(names)) if names else "none"


def handle(raw_args: str = "") -> str:
    parts = (raw_args or "").split(None, 1)
    action = parts[0].lower() if parts else "status"
    if action == "status":
        return _status()
    if action == "reload":
        return _reload()
    if action == "lock":
        return _lock()
    if action == "unlock":
        return (
            "Not from chat: a password typed here stays in the chat history. "
            + _UNLOCK_HINT
        )
    return _USAGE


def _locked(cfg: dict) -> bool:
    if cfg.get("auto_unlock"):
        return False
    session_env = str(cfg.get("session_env") or "BW_SESSION")
    return not (vw_session.read_session(get_hermes_home()) or os.environ.get(session_env))


def _status() -> str:
    cfg = _vw_cfg()
    if not cfg.get("enabled"):
        return "Vaultwarden is disabled (secrets.vaultwarden.enabled is false)."
    if cfg.get("auto_unlock"):
        mode = "auto-unlock (opt-in)"
    else:
        mode = "user-driven unlock"
    state = "locked" if _locked(cfg) else "unlocked"
    return f"Vaultwarden: {state}; mode: {mode}."


def _reload() -> str:
    cfg = _vw_cfg()
    if not cfg.get("enabled"):
        return "Vaultwarden is disabled (secrets.vaultwarden.enabled is false)."
    if _locked(cfg):
        return "The vault is locked. " + _UNLOCK_HINT
    try:
        staged = vw_apply.stage(load_config().get("secrets") or {}, cfg, get_hermes_home())
    except vw_apply.StageError as exc:
        return f"Reload failed: {exc}"
    exported = vw_apply.commit(staged)
    return f"Reloaded. Exported {len(exported)} variable(s): {_names(exported)}."


def _lock() -> str:
    cfg = _vw_cfg()
    home = get_hermes_home()
    vw_session.clear_session(home)
    vw.clear_caches(home)
    binary = vw.find_bw(cfg.get("binary_path"))
    if binary is not None:
        try:
            vw._run_bw(binary, "lock")
        except RuntimeError:
            pass
    unset = vw_apply.forget_applied()
    return f"Locked. Unset {len(unset)} variable(s): {_names(unset)}."
