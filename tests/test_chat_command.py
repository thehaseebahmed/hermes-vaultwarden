"""`/vaultwarden status|reload|lock`: control from chat, never a password in chat."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from unittest import mock

import pytest
from agent.secret_sources import registry

import vw_apply
import vw_chat
import vw_session as vws
import vw_source as vw

_CFG = {"enabled": True, "item_name": "Hermes", "binary_path": "/usr/local/bin/bw"}
_NAME = "OPENROUTER_API_KEY"


def _proc(*, stdout="", stderr="", returncode=0):
    proc = mock.MagicMock()
    proc.stdout, proc.stderr, proc.returncode = stdout, stderr, returncode
    return proc


@pytest.fixture
def env(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    monkeypatch.setattr(vws, "_FALLBACK_DIR", tmp_path / "no-shm")
    monkeypatch.delenv("BW_SESSION", raising=False)
    monkeypatch.setenv(_NAME, "x")
    monkeypatch.delenv(_NAME)  # monkeypatch restores it after the test
    vw._CACHE.clear()
    vw_apply._reset_for_tests()
    registry._reset_registry_for_tests()
    registry.register_source(vw.VaultwardenSource())

    state = {"item": {"fields": [{"name": _NAME, "value": "sk-vault", "type": 1}]}, "calls": []}

    def fake(argv, **kwargs):
        state["calls"].append(list(argv))
        if argv[1] == "get":
            return _proc(stdout=json.dumps(state["item"]))
        return _proc(stdout="tok-123" if argv[1] == "unlock" else "")

    monkeypatch.setattr(vw, "run_secret_cli", fake)
    monkeypatch.setattr(vw, "find_bw", lambda *_: Path("/usr/local/bin/bw"))
    monkeypatch.setattr(vw_chat, "load_config",
                        lambda: {"secrets": {"vaultwarden": copy.deepcopy(_CFG)}})
    monkeypatch.setattr(vw_chat, "get_hermes_home", lambda: tmp_path)
    yield state
    registry._reset_registry_for_tests()
    vw_apply._reset_for_tests()


def test_unlock_then_chat_reload_exports_vault_fields(env, tmp_path):
    vws.write_session(tmp_path, "tok-123")

    reply = vw_chat.handle("reload")

    assert os.environ[_NAME] == "sk-vault"
    assert _NAME in reply
    assert "sk-vault" not in reply and "tok-123" not in reply


def test_chat_reload_picks_up_a_rotated_value(env, tmp_path):
    vws.write_session(tmp_path, "tok-123")
    vw_chat.handle("reload")
    env["item"] = {"fields": [{"name": _NAME, "value": "sk-rotated", "type": 1}]}
    vw._CACHE.clear()

    vw_chat.handle("reload")

    assert os.environ[_NAME] == "sk-rotated"


def test_chat_reload_while_locked_says_how_to_unlock(env):
    reply = vw_chat.handle("reload")

    assert "hermes vaultwarden unlock" in reply
    assert _NAME not in os.environ


def test_chat_lock_removes_session_and_exported_vars(env, tmp_path):
    vws.write_session(tmp_path, "tok-123")
    vw_chat.handle("reload")
    assert os.environ[_NAME] == "sk-vault"

    reply = vw_chat.handle("lock")

    assert vws.read_session(tmp_path) == ""
    assert _NAME not in os.environ
    assert _NAME in reply
    assert any(c[1] == "lock" for c in env["calls"])


def test_chat_lock_keeps_a_value_that_is_not_the_vaults(env, tmp_path, monkeypatch):
    vws.write_session(tmp_path, "tok-123")
    vw_chat.handle("reload")
    monkeypatch.setenv(_NAME, "set-by-hand")

    vw_chat.handle("lock")

    assert os.environ[_NAME] == "set-by-hand"


def test_chat_status_never_prints_values(env, tmp_path):
    vws.write_session(tmp_path, "tok-123")

    reply = vw_chat.handle("status")

    assert "unlocked" in reply.lower()
    assert "tok-123" not in reply and "sk-vault" not in reply


def test_chat_cannot_unlock_with_a_password(env):
    reply = vw_chat.handle("unlock hunter2")

    assert "hermes vaultwarden unlock" in reply
    assert not any(c[1] == "unlock" for c in env["calls"])


def test_register_adds_the_chat_command():
    import importlib

    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "vw_plugin_pkg", Path(__file__).resolve().parent.parent / "__init__.py",
        submodule_search_locations=[str(Path(__file__).resolve().parent.parent)],
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ctx = mock.Mock()

    module.register(ctx)

    ctx.register_secret_source.assert_called_once()
    ctx.register_cli_command.assert_called_once()
    ctx.register_command.assert_called_once()
    assert ctx.register_command.call_args.args[0] == "vaultwarden"
    assert callable(ctx.register_command.call_args.args[1])


def test_lock_drops_cached_secrets_so_the_next_read_hits_bw(env, tmp_path, monkeypatch):
    cached_cfg = {**_CFG, "cache_ttl_seconds": 300}
    monkeypatch.setattr(vw_chat, "load_config",
                        lambda: {"secrets": {"vaultwarden": copy.deepcopy(cached_cfg)}})
    vws.write_session(tmp_path, "tok-123")
    vw.VaultwardenSource().fetch(dict(cached_cfg), tmp_path)
    reads = lambda: sum(1 for c in env["calls"] if c[1:3] == ["get", "item"])
    before = reads()

    vw_chat.handle("lock")
    vws.write_session(tmp_path, "tok-123")  # same token, as after re-unlocking
    vw.VaultwardenSource().fetch(dict(cached_cfg), tmp_path)

    assert reads() == before + 1
