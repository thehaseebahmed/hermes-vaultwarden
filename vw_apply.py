"""Stage a full secret-source pass in a private mapping, then optionally commit it.

Shared by ``hermes vaultwarden sync`` and the chat ``/vaultwarden reload``.
Staging runs the normal orchestration, so protected variables,
``preserve_existing``, mapped-vs-bulk precedence, first-claim-wins and
provenance all hold.  Committing copies only Vaultwarden-attributed values
into ``os.environ``; it never changes ``override_existing`` semantics.
"""

from __future__ import annotations

import hashlib
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Set

from agent.secret_sources import registry as secret_registry


# name -> SHA-256 of the value the vault last offered in this process.  Digests
# only: they let `lock` unset a variable still holding the vault's value, and
# `reload` replace it with a rotated one, without keeping a second plaintext copy
# and without touching a value somebody set by hand.
_OFFERED: Dict[str, str] = {}
_OFFERED_LOCK = threading.Lock()


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def remember(secrets: Mapping[str, str]) -> None:
    with _OFFERED_LOCK:
        _OFFERED.update({name: _digest(value) for name, value in secrets.items()})


def _still_vault_supplied(env: Mapping[str, str]) -> List[str]:
    with _OFFERED_LOCK:
        return [n for n, d in _OFFERED.items() if n in env and _digest(env[n]) == d]


def forget_applied() -> List[str]:
    """Unset every variable that still holds a value the vault offered; return their names."""
    names = _still_vault_supplied(os.environ)
    for name in names:
        os.environ.pop(name, None)
    with _OFFERED_LOCK:
        _OFFERED.clear()
    return sorted(names)


def _reset_for_tests() -> None:
    with _OFFERED_LOCK:
        _OFFERED.clear()


class StageError(RuntimeError):
    """The staged pass could not produce a Vaultwarden result."""


@dataclass
class Staged:
    report: Any
    vw_report: Any
    staged_env: Dict[str, str]
    orchestrated_cfg: dict
    attributed: Set[str] = field(default_factory=set)
    names: List[str] = field(default_factory=list)


def stage(secrets_cfg: dict, vw_cfg: dict, home: Path) -> Staged:
    orchestrated_cfg = dict(secrets_cfg) if isinstance(secrets_cfg, dict) else {}
    orchestrated_vw_cfg = dict(vw_cfg)
    orchestrated_vw_cfg["cache_ttl_seconds"] = 0
    orchestrated_cfg["vaultwarden"] = orchestrated_vw_cfg
    staged_env = dict(os.environ)
    # A value the vault supplied earlier must not block its own rotation.
    for name in _still_vault_supplied(staged_env):
        staged_env.pop(name, None)
    report = secret_registry.apply_all(orchestrated_cfg, home, environ=staged_env)
    vw_report = next((sr for sr in report.sources if sr.name == "vaultwarden"), None)
    if vw_report is None:
        raise StageError(
            "Vaultwarden secret source is not registered in the Hermes orchestrator."
        )
    if not vw_report.result.ok:
        raise StageError(f"Fetch failed: {vw_report.result.error}")
    attributed = {
        name
        for name, provenance in report.provenance.items()
        if provenance.source == "vaultwarden"
    }
    names = sorted(
        set(vw_report.result.secrets)
        | attributed
        | set(vw_report.skipped_existing)
        | set(vw_report.skipped_claimed)
        | set(vw_report.skipped_protected)
        | set(vw_report.skipped_invalid)
    )
    return Staged(report, vw_report, staged_env, orchestrated_cfg, attributed, names)


def commit(staged: Staged) -> List[str]:
    """Export the attributed values into this process; return their names."""
    exported = sorted(staged.attributed)
    for key in exported:
        os.environ[key] = staged.staged_env[key]
    return exported
