"""User-driven unlock: the session lives in a RAM-backed private file, never in .env."""

from __future__ import annotations

import argparse
import json
import os
import stat
from pathlib import Path
from unittest import mock

import pytest
from agent.secret_sources.base import ErrorKind

import vw_cli as cli
import vw_session as sess
import vw_source as vw

_ITEM = {"fields": [{"name": "OPENROUTER_API_KEY", "value": "sk-vault", "type": 1}]}
_CFG = {"enabled": True, "item_name": "Hermes", "binary_path": "/usr/local/bin/bw"}


def _proc(*, stdout="", stderr="", returncode=0):
    proc = mock.MagicMock()
    proc.stdout, proc.stderr, proc.returncode = stdout, stderr, returncode
    return proc


@pytest.fixture
def ramdir(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    monkeypatch.setattr(sess, "_FALLBACK_DIR", tmp_path / "no-shm")
    monkeypatch.delenv("BW_SESSION", raising=False)
    vw._CACHE.clear()
    return run


@pytest.fixture
def bw(monkeypatch, tmp_path):
    """Fake bw: records every call; `unlock` mints tok-123, `get item` returns _ITEM."""
    calls = []

    def fake(argv, **kwargs):
        calls.append((list(argv), dict(kwargs.get("extra_env") or {})))
        verb = argv[1]
        if verb == "unlock":
            return _proc(stdout="tok-123")
        if verb == "get":
            return _proc(stdout=json.dumps(_ITEM))
        return _proc()

    monkeypatch.setattr(vw, "run_secret_cli", fake)
    monkeypatch.setattr(vw, "find_bw", lambda *_: Path("/usr/local/bin/bw"))
    monkeypatch.setattr(cli, "load_config", lambda: {"secrets": {"vaultwarden": dict(_CFG)}})
    monkeypatch.setattr(cli, "get_hermes_home", lambda: tmp_path)
    return calls


def test_unlock_writes_private_session_that_fetch_uses(ramdir, bw, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "masked_secret_prompt", lambda *_a, **_k: "master-pw")
    saved_env = []
    monkeypatch.setattr("hermes_cli.config.save_env_value", lambda *a: saved_env.append(a))

    assert cli.cmd_unlock(argparse.Namespace()) == 0

    unlock_argv, unlock_env = next(c for c in bw if c[0][1] == "unlock")
    assert "master-pw" not in " ".join(unlock_argv)
    assert "master-pw" in unlock_env.values()
    files = [p for p in ramdir.rglob("*") if p.is_file()]
    assert len(files) == 1
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
    assert stat.S_IMODE(files[0].parent.stat().st_mode) == 0o700
    assert files[0].read_text().strip() == "tok-123"
    assert saved_env == []

    result = vw.VaultwardenSource().fetch(dict(_CFG), tmp_path)

    assert result.ok, result.error
    assert result.secrets == {"OPENROUTER_API_KEY": "sk-vault"}
    _argv, get_env = next(c for c in bw if c[0][1:3] == ["get", "item"])
    assert get_env["BW_SESSION"] == "tok-123"


def test_lock_removes_session(ramdir, bw, tmp_path):
    sess.write_session(tmp_path, "tok-123")
    assert sess.read_session(tmp_path) == "tok-123"

    assert cli.cmd_lock(argparse.Namespace()) == 0

    assert sess.read_session(tmp_path) == ""
    assert not [p for p in ramdir.rglob("*") if p.is_file()]
    assert any(c[0][1] == "lock" for c in bw)


def test_unlock_refuses_without_ram_backed_dir(bw, monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(sess, "_FALLBACK_DIR", tmp_path / "no-shm")
    asked = mock.Mock(return_value="master-pw")
    monkeypatch.setattr(cli, "masked_secret_prompt", asked)

    assert cli.cmd_unlock(argparse.Namespace()) == 1

    asked.assert_not_called()
    assert not any(c[0][1] == "unlock" for c in bw)


def test_session_file_ignored_unless_private(ramdir, tmp_path):
    sess.write_session(tmp_path, "tok-123")
    path = next(p for p in ramdir.rglob("*") if p.is_file())

    path.chmod(0o644)
    assert sess.read_session(tmp_path) == ""

    path.chmod(0o600)
    assert sess.read_session(tmp_path) == "tok-123"

    target = path.with_name("elsewhere")
    path.rename(target)
    path.symlink_to(target)
    assert sess.read_session(tmp_path) == ""


def test_fetch_without_any_session_does_not_auto_unlock(ramdir, bw, monkeypatch, tmp_path):
    mint = mock.Mock(return_value="minted")
    monkeypatch.setattr(vw, "mint_session", mint)

    result = vw.VaultwardenSource().fetch(dict(_CFG), tmp_path)

    assert result.error_kind == ErrorKind.NOT_CONFIGURED
    assert "hermes vaultwarden unlock" in result.error
    mint.assert_not_called()
    assert "auto_unlock" not in _CFG


def test_existing_env_session_still_fetches(ramdir, bw, monkeypatch, tmp_path):
    monkeypatch.setenv("BW_SESSION", "legacy-token")

    result = vw.VaultwardenSource().fetch(dict(_CFG), tmp_path)

    assert result.ok, result.error
    _argv, get_env = next(c for c in bw if c[0][1:3] == ["get", "item"])
    assert get_env["BW_SESSION"] == "legacy-token"


def _builtin(monkeypatch, token):
    import importlib

    unlock = importlib.import_module("agent.vault_backends.unlock")
    monkeypatch.setattr(unlock, "get_session_token", lambda backend: token if backend == "bitwarden" else None)


def test_fetch_uses_hermes_builtin_bitwarden_unlock(ramdir, bw, monkeypatch, tmp_path):
    _builtin(monkeypatch, "builtin-tok")
    sess.write_session(tmp_path, "tok-123")  # the built-in unlock is the newer intent
    monkeypatch.setenv("BW_SESSION", "legacy-token")

    result = vw.VaultwardenSource().fetch(dict(_CFG), tmp_path)

    assert result.ok, result.error
    _argv, get_env = next(c for c in bw if c[0][1:3] == ["get", "item"])
    assert get_env["BW_SESSION"] == "builtin-tok"


def test_fetch_without_builtin_unlock_module_falls_back(ramdir, bw, monkeypatch, tmp_path):
    import sys

    monkeypatch.setitem(sys.modules, "agent.vault_backends.unlock", None)
    sess.write_session(tmp_path, "tok-123")

    result = vw.VaultwardenSource().fetch(dict(_CFG), tmp_path)

    assert result.ok, result.error
    _argv, get_env = next(c for c in bw if c[0][1:3] == ["get", "item"])
    assert get_env["BW_SESSION"] == "tok-123"


def test_builtin_unlock_is_ignored_in_auto_unlock_mode(ramdir, bw, monkeypatch, tmp_path):
    _builtin(monkeypatch, "builtin-tok")
    mint = mock.Mock(return_value="minted")
    monkeypatch.setattr(vw, "mint_session", mint)
    monkeypatch.setenv("BW_CLIENTID", "user.x")
    monkeypatch.setenv("BW_CLIENTSECRET", "s")
    monkeypatch.setenv("BW_MASTER_PASSWORD", "p")
    cfg = {**_CFG, "auto_unlock": True, "server_url": "https://vault.example.com"}

    result = vw.VaultwardenSource().fetch(cfg, tmp_path)

    assert result.ok, result.error
    mint.assert_called_once()
    _argv, get_env = next(c for c in bw if c[0][1:3] == ["get", "item"])
    assert get_env["BW_SESSION"] == "minted"


def test_cli_lock_drops_cached_secrets(ramdir, bw, monkeypatch, tmp_path):
    cfg = {**_CFG, "cache_ttl_seconds": 300}
    monkeypatch.setattr(cli, "load_config", lambda: {"secrets": {"vaultwarden": dict(cfg)}})
    sess.write_session(tmp_path, "tok-123")
    vw.VaultwardenSource().fetch(dict(cfg), tmp_path)
    reads = lambda: sum(1 for c in bw if c[0][1:3] == ["get", "item"])
    before = reads()

    cli.cmd_lock(argparse.Namespace())
    sess.write_session(tmp_path, "tok-123")
    vw.VaultwardenSource().fetch(dict(cfg), tmp_path)

    assert reads() == before + 1
