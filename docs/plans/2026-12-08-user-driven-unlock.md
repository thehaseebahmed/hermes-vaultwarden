# The bot gets Vaultwarden secrets after a user-driven unlock that never writes the session to persistent disk

## Goals
- **G1** After a user-driven unlock, the bot can use secrets from Vaultwarden, and the session token is never written to `.env` or any other persistent file.
- **G2** The user unlocks on the host with a hidden master-password prompt (`hermes vaultwarden unlock`) and locks with `hermes vaultwarden lock`.
- **G3** `hermes vaultwarden setup` without `--auto-unlock` no longer writes `BW_SESSION` to `.env`. A `BW_SESSION` that is already in the environment keeps working.
- **G4** From chat, the user can check, reload and lock the vault (`/vaultwarden status|reload|lock`) without typing a password into chat.
- **G5** Hermes' built-in Bitwarden unlock (Credential Vault: masked CLI prompt, Desktop "Passwords & Logins → Unlock") also unlocks the secret source in that process.
- **G6** Auto-login stays opt-in: `auto_unlock` defaults to `false`.

## Non-goals
- Typing the master password into a chat message (`/vaultwarden unlock <password>`): the user chose host CLI unlock instead (Q1).
- Reloading secrets automatically when the user unlocks. The user runs `/vaultwarden reload` or restarts Hermes.
- Changes to auto-unlock mode beyond pinning its default.

## Change map
| Layer | Status | Goals | Tested at |
|---|---|---|---|
| Session store (RAM-backed session file, per profile) | new | G1, G2 | `vw_session` functions, driven through `VaultwardenSource.fetch` and the CLI commands |
| Secret source (`vw_source.VaultwardenSource.fetch`: session resolution) | changed | G1, G5, G6 | `VaultwardenSource.fetch` with a mocked `bw` |
| CLI (`hermes vaultwarden unlock`, `lock`, `setup`) | changed | G2, G3 | `vw_cli.cmd_*` with argparse namespaces |
| Staged apply (orchestrated fetch committed to the current process) | changed | G4 | `vw_cli.cmd_sync --apply`, and the chat reload |
| Chat command (`/vaultwarden`) | new | G4 | the handler registered through `ctx.register_command` |
| Plugin registration (`__init__.register`) | changed | G4 | `register()` with a fake context |
| Docs (README, FAQ) | changed | G1–G5 | read |

## Flows
### F1: user unlocks on the host, then reloads from chat (happy path, new). Test: "test_unlock_then_chat_reload_exports_vault_fields"
```mermaid
sequenceDiagram
  actor User
  participant CLI as CLI
  participant Store as Session store
  participant Chat as Chat command
  participant Apply as Staged apply
  participant Source as Secret source
  User->>CLI: hermes vaultwarden unlock (hidden password)
  CLI->>CLI: bw unlock --passwordenv (password only in child env)
  CLI->>Store: write session (0600, RAM-backed dir 0700)
  User->>Chat: /vaultwarden reload
  Chat->>Apply: stage and commit
  Apply->>Source: fetch()
  Source->>Store: read session
  Source-->>Apply: vault item fields
  Apply-->>Chat: names exported (never values)
  Chat-->>User: "Exported N secret(s)"
```

### F2: user locks from chat (edge case, new). Test: "test_chat_lock_removes_session_and_exported_vars"
```mermaid
sequenceDiagram
  actor User
  participant Chat as Chat command
  participant Store as Session store
  User->>Chat: /vaultwarden lock
  Chat->>Store: delete session file, bw lock
  Chat->>Chat: unset vars this source exported in this process
  Chat-->>User: "Locked"
```

### F3: Hermes' built-in unlock feeds the source (new). Test: "test_fetch_uses_hermes_builtin_bitwarden_unlock"
```mermaid
sequenceDiagram
  actor User
  participant Source as Secret source
  User->>Source: (unlocked Bitwarden via Hermes Credential Vault in this process)
  Source->>Source: session = built-in token, else session file, else BW_SESSION
  Source-->>User: fields applied on next fetch or /vaultwarden reload
```

## Steps
1. **Preparatory refactor: pull the staged apply out of `cmd_sync`.** Prepares: 4. After: none. Layers: Staged apply. Check: the existing `test_sync_*` tests, green before and after. Done.
2. **Host unlock and lock through a RAM-backed session file that fetch reads.** Goals: G1, G2, G6. After: none. Layers: Session store, Secret source, CLI, Docs. Check: "test_unlock_writes_private_session_that_fetch_uses", "test_lock_removes_session", "test_unlock_refuses_without_ram_backed_dir", "test_fetch_without_any_session_does_not_auto_unlock", red then green. Done.
3. **Setup stops writing `BW_SESSION` to `.env`.** Goals: G3. After: 2. Layers: CLI, Docs. Check: "test_setup_session_mode_never_writes_env" (replaces `test_setup_session_flag_is_saved_to_env`), plus a test that an existing `BW_SESSION` still fetches, red then green. Done.
4. **Chat `/vaultwarden status|reload|lock`.** Goals: G4. After: 1, 2. Layers: Chat command, Staged apply, Plugin registration, Docs. Check: F1's and F2's tests, red then green. Done.
5. **Hermes' built-in Bitwarden unlock token feeds fetch.** Goals: G5. After: 2. Layers: Secret source, Docs. Check: F3's test, plus "test_fetch_without_builtin_unlock_module_falls_back", red then green. Done.

Layer overlap: steps 3 and 5 share no layer (CLI vs Secret source). Steps 2, 4 and 5 all touch the Secret source or Docs, so the build runs a single lane in order 1–5.

## Decisions
- **The master password is typed on the host, not in chat.** Made by the user (Q1), because a chat command cannot delete the user's message, so the password would stay in the platform's history.
- **Setup never writes `BW_SESSION` to `.env`, but an existing one is still read.** Made by the user (Q2), because a plaintext token on disk was the gap to close, and reading old configs keeps them working.
- **Support Hermes' built-in Bitwarden unlock.** Made by the user (Q1, free-text answer), because it is the unlock the user already reaches from Hermes' own surfaces.
- **The session file lives under `$XDG_RUNTIME_DIR`, else `/dev/shm`; with neither, `unlock` refuses.** Made by the agent, because both are RAM-backed and cleared at reboot or logout. A silent fallback to a disk temp dir (macOS `/var/folders`) would break G1.
- **The session file is read only when it is a regular file owned by the current user, mode 0600, in a 0700 directory, with no symlinks.** Made by the agent, because `/dev/shm` is world-writable and another user could plant a file there.
- **Session priority in fetch: built-in unlock token, then the session file, then `BW_SESSION`.** Made by the agent, because an explicit unlock in this process is the most recent intent, and the env var is the legacy path.
- **`lock` deletes the file, runs `bw lock`, and in chat also unsets the vars this source exported in this process.** Made by the agent, because a user who locks expects the bot to stop holding the secrets, not just the session.
- **The boundary is a separate session store module that fetch and the CLI both call, not session-file logic folded into `vw_source.py`.** Made by the agent. The other place it could go is inside `fetch()` itself; a module of a few functions keeps the 1,350-line source file from growing, and the CLI uses it without importing source internals (KISS). Nothing is added beyond what the five goals need (YAGNI).
- **The plan skipped wdyt's arena** (lfg-lean drops it). Made by the agent.

## Risks
- **The bot's own terminal runs as you and can read the session file,** just as it can read `.env` today. Hermes strips `BW_SESSION` from child environments, but not files. Only the built-in unlock (G5) keeps the token out of the filesystem. To close this, run the terminal tool in a container backend, or plugins out of process.
- **G5 imports `agent.vault_backends.unlock`, which is not in Hermes' public plugin API.** `hermes plugins validate` will warn, and a Hermes refactor can break it. The import is guarded (G5 turns off, nothing crashes), and the weekly hermes-main canary in CI will flag it.
- **The built-in unlock shares bw's default data directory with this plugin's session mode.** Both must be logged in to the same Vaultwarden server. A `bw lock` from either side locks both.
- **After a reboot the gateway starts locked.** Secrets are missing until the user unlocks and reloads; that is the price of no persistent session.
- **Chat commands obey Hermes' slash-command access policy (`allow_admin_from`).** Without one, anyone allowed to talk to the bot can reload or lock. No one can unlock from chat.

## Not now
- An `unlock` that tells a running gateway to reload by itself, from grilling.
- An idle timeout for the session file, matching the built-in unlock's 30 minutes, from research into `agent/vault_backends/unlock.py`.
