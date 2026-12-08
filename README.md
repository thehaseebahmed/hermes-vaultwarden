# hermes-vaultwarden

Hermes Agent plugin: pull env vars from a **Vaultwarden** (or Bitwarden
Password Manager) vault item's custom fields at process startup, via the
`bw` CLI.

Vaultwarden implements the Bitwarden *Password Manager* API — not
*Secrets Manager* — so Hermes' bundled `secrets.bitwarden` source (which
uses the `bws` CLI) does not work with self-hosted Vaultwarden
instances.  This plugin bridges that gap as an external
[`SecretSource`](https://github.com/NousResearch/hermes-agent) plugin
(successor to in-tree PR
[#42300](https://github.com/NousResearch/hermes-agent/pull/42300),
reworked for the pluggable interface introduced in
[#59498](https://github.com/NousResearch/hermes-agent/pull/59498)).

## Install

Clone the repository, then symlink or copy it to
`$HERMES_HOME/plugins/vaultwarden`.

User plugins are **opt-in** — add the plugin to `plugins.enabled` in
`~/.hermes/config.yaml` (the setup wizard does this for you):

```yaml
plugins:
  enabled:
    - vaultwarden
```

Install the `bw` CLI (not auto-installed): `npm install -g @bitwarden/cli`,
snap, or the native binary from https://bitwarden.com/help/cli/.

## Setup modes

### Unattended services (recommended)

Create a **personal API key** for the dedicated Bitwarden/Vaultwarden account.
This is not a Bitwarden Secrets Manager organization access token (see the
[FAQ](FAQ.md) if `bw login --apikey` rejects it). Supply the
three bootstrap values to the Hermes process without writing them to
`config.yaml`:

```bash
export BW_CLIENTID='user.…'
export BW_CLIENTSECRET='…'
export BW_MASTER_PASSWORD='…'
hermes vaultwarden setup --auto-unlock \
  --server-url https://your-vaultwarden.example.com \
  --item-id '<vault-item-uuid>'
```

At startup the plugin checks the CLI state, logs in with `bw login --apikey`
only when unauthenticated, and unlocks with `bw unlock --passwordenv … --raw`.
The session token remains in process memory; any `BW_SESSION` already present
in the environment is ignored in this mode (with a warning), since it was not
issued for the isolated CLI state. Each Hermes profile gets isolated
CLI state under `$HERMES_HOME/plugin-data/vaultwarden/bw-cli`, so profiles do
not share login state. Within one process, a session is reused only after a
successful vault read. If a cached session expires, the plugin mints once and
retries the read once, including when the CLI is logged out. Sessions are
never persisted for reuse across processes.
Set `remint_on_auth_expired: false` to disable both reuse and recovery; auto
mode then mints on every fetch. Session mode is unaffected.

Unattended mode requires an explicit HTTPS `server_url` and verifies that the
CLI persisted it before sending credentials. Sandboxed wrappers that cannot
write the profile directory therefore fail closed; use Bitwarden's standalone
CLI artifact or grant the wrapper access to `$HERMES_HOME`.
Use `--binary-path /absolute/path/to/bw` to pin the standalone CLI when a
desktop package also exposes a sandboxed `bw` wrapper on `PATH`.

For system services, inject the three bootstrap variables with your service
manager's secret/credential facility. Do not put values in unit files or
`config.yaml`.

#### From a keyring or password manager (`credentials_command`)

To keep the three values out of `.env` and the service environment, let the
plugin ask a helper for them. The helper is a fast, non-interactive command
run via `/bin/sh -c` that prints `KEY=VALUE` lines, for example from the
desktop keyring with `secret-tool`:

```yaml
secrets:
  vaultwarden:
    auto_unlock: true
    credentials_command: >-
      id=$(secret-tool lookup service hermes-bw key BW_CLIENTID) &&
      sec=$(secret-tool lookup service hermes-bw key BW_CLIENTSECRET) &&
      pw=$(secret-tool lookup service hermes-bw key BW_MASTER_PASSWORD) &&
      printf 'BW_CLIENTID=%s\nBW_CLIENTSECRET=%s\nBW_MASTER_PASSWORD=%s\n' "$id" "$sec" "$pw"
```

- Store the entries once with `secret-tool store --label=… service hermes-bw key BW_CLIENTID`
  (and likewise for the other two). The value is read without echo. Chaining the
  lookups with `&&` makes a missing entry fail clearly instead of passing an empty value.
- `hermes vaultwarden setup --auto-unlock --credentials-command '…'` uses the helper
  for its own login test and saves it. Without the flag, setup reuses the configured
  command, and `--credentials-command ''` removes it.
- It runs only in auto-unlock mode, and only when the environment lacks one of
  the three names (an explicit `.env`/shell value keeps precedence). Output
  names other than the configured `client_id_env` / `client_secret_env` /
  `master_password_env` are ignored.
- Values stay in the plugin's memory just long enough to mint and fingerprint
  the session. They are never written to `.env`, `os.environ` or disk, and
  they are redacted from diagnostics.
- The helper's stderr is discarded. Failures report only an exit code or a
  timeout (`credentials_command_timeout_seconds`, default 5 s). The keyring
  must already be unlocked: a prompt cannot be answered.
- The command string lives in `config.yaml`, so it must not contain secrets
  itself. A rotated value in the keyring triggers a fresh mint on the next fetch.

If the Vaultwarden endpoint uses a private CA, set `NODE_EXTRA_CA_CERTS` to its
PEM certificate path. The plugin passes only that standard trust-path variable
to `bw`; it never disables TLS verification.

### Interactive session (default; auto-login stays off)

The user unlocks the vault; nothing unlocks it on its own.

```bash
bw config server https://your-vaultwarden.example.com
bw login                              # once
hermes vaultwarden unlock             # hidden master-password prompt
hermes vaultwarden setup --item-id '<vault-item-uuid>'
```

`unlock` runs `bw unlock --passwordenv` (the password reaches only that child's
environment) and keeps the resulting session in a `0600` file under
`$XDG_RUNTIME_DIR` or `/dev/shm`: RAM-backed, gone at reboot or logout, and not
part of any backup of `$HERMES_HOME`. If neither directory exists, `unlock`
refuses rather than writing the session to disk. `hermes vaultwarden lock`
deletes it and runs `bw lock`.

Setup never writes `BW_SESSION` to `.env`. It takes a session from `--session`
(which goes to the same RAM-backed file), an exported `BW_SESSION`, or a prior
`unlock`; with none, it runs `unlock` for you. An existing `BW_SESSION` in
`.env` from an older setup is still read, but you can delete it.

Hermes' own Bitwarden unlock also counts: if you unlock Bitwarden in the
Credential Vault (the masked CLI prompt, or Desktop's Passwords & Logins →
Unlock), the next secret load in that process uses its token, and `/vaultwarden
reload` applies it. That token never touches the filesystem, so it is the
tightest option. It takes priority over the file and `BW_SESSION`. Caveats: it
relies on an internal Hermes module (`agent.vault_backends.unlock`, not in the
public plugin API, so `hermes plugins validate` warns and a Hermes update can
break it; the plugin then simply ignores it), it shares `bw`'s default data
directory with this mode so both must use the same server, and `bw lock` from
either side locks both.

After a reboot the gateway starts locked: run `hermes vaultwarden unlock`, then
reload (below).

Secrets are read from **one vault item's custom fields** — name each
field after the env var it should set (e.g. `OPENROUTER_API_KEY`).
The item's structural `login.username` / `login.password` / `notes`
are not custom fields and are ignored unless you opt in — either
answer the wizard's prompts (blank = skip) or pass
`--username-env` / `--password-env` / `--notes-env` for non-interactive
runs (see Config below). Re-running `setup` and leaving a binding blank
clears it from `config.yaml`.

## Commands

| Command | What it does |
|---|---|
| `hermes vaultwarden setup` | Configure authentication and select an item; `--item-id` is preferred |
| `hermes vaultwarden unlock` | Hidden master-password prompt on the host; the session is kept in a RAM-backed `0600` file (`$XDG_RUNTIME_DIR` or `/dev/shm`), never in `.env`. Refuses when neither exists |
| `hermes vaultwarden lock` | Delete that session file, clear cached secrets, forget Hermes' own in-process Bitwarden unlock and run `bw lock` |
| `hermes vaultwarden status` | Config, binary, server, and bootstrap-variable presence (never values) |
| `hermes vaultwarden sync` | `bw sync` + fresh orchestrated fetch, dry-run table; `--apply` commits only Vaultwarden-attributed values to the current process |
| `hermes vaultwarden reset-auth` | Log out only this Hermes profile's isolated `bw` state |
| `hermes vaultwarden disable` | Flips `secrets.vaultwarden.enabled` to false and clears the disk cache |

## Chat command

`/vaultwarden status | reload | lock` works from any Hermes chat surface.
There is no `unlock`: a message cannot be deleted by the plugin, so a master
password typed into chat would stay in the platform's history. Unlock on the
host (`hermes vaultwarden unlock`) or with Hermes' own masked prompt, then:

| Command | What it does |
|---|---|
| `/vaultwarden status` | Locked or unlocked, and the mode. Never prints a value |
| `/vaultwarden reload` | Re-reads the vault item and exports its fields into the running process. A value the vault supplied earlier is replaced by its rotation; a value set by `.env`, the shell or another source is left alone |
| `/vaultwarden lock` | Deletes the stored session, forgets Hermes' own Bitwarden unlock, runs `bw lock`, clears the plaintext cache (`cache_ttl_seconds`), and unsets every variable that still holds a value the vault supplied. A variable you set by hand to a different value stays |

Replies list variable names only. Chat commands follow Hermes' slash-command
access policy (`allow_admin_from`); without one, anyone who may talk to the bot
may reload or lock.

## Config (`secrets.vaultwarden.*` in config.yaml)

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Master switch |
| `session_env` | `BW_SESSION` | Env var holding a `bw unlock --raw` token you exported yourself; the RAM-backed session from `unlock` is read first |
| `auto_unlock` | `false` | Mint a memory-only session from personal API-key credentials (`session_env` is then ignored) |
| `remint_on_auth_expired` | `true` | Reuse proven in-memory auto-unlock sessions and retry once after expiry |
| `credentials_command` | `""` | Auto-unlock helper printing `KEY=VALUE` credential lines (e.g. `secret-tool lookup`); fills names missing from the environment, in memory only |
| `credentials_command_timeout_seconds` | `5` | Hard timeout for one `credentials_command` run |
| `client_id_env` | `BW_CLIENTID` | Name of the personal API-key client-ID env var |
| `client_secret_env` | `BW_CLIENTSECRET` | Name of the personal API-key client-secret env var |
| `master_password_env` | `BW_MASTER_PASSWORD` | Name of the master-password env var |
| `server_url` | — | Vaultwarden URL used by this profile's isolated CLI state |
| `item_id` | — | Immutable vault item UUID (preferred; wins over `item_name`) |
| `item_name` | — | Vault item whose custom fields become env vars; `setup` stores only one of the two. Both accept `${VAR}` / `${env:VAR}` refs, resolved from the Hermes environment |
| `username_env` | — | Env var for `login.username`; unset = not exported |
| `password_env` | — | Env var for `login.password`; unset = not exported |
| `notes_env` | — | Env var for the item's `notes`; unset = not exported |
| `override_existing` | `false` (setup writes `true` in session mode) | Overwrite vars already set by `.env`/shell (never another secret source) |
| `sync_interval_seconds` | `300` | Skip the network `bw sync` when the CLI state synced less than this ago; `0` syncs on every fetch |
| `cache_ttl_seconds` | `0` | Plaintext cache TTL; disabled by default |
| `binary_path` | — | Pin an exact `bw` binary path |
| `timeout_seconds` | `120` | Orchestrator wall-clock budget around the fetch |

Existing `BW_SESSION` + `item_name` configurations remain supported. Re-run
setup to migrate to unattended authentication and immutable `item_id` lookup.

## Behaviour & caveats

- **Bulk source**: all custom fields of the item are offered implicitly.
  Explicit mapped bindings (e.g. 1Password `env:` entries) outrank them
  on contested vars; conflicts are warned, never silently clobbered.
- **Login/notes bindings**: `username_env`/`password_env`/`notes_env`
  are opt-in — there's no default name to guess a structural field
  into, so unset means not exported. If a binding's target name also
  matches a custom field, the login/notes value wins and a warning is
  emitted.
- Bootstrap variables are **protected** — vault fields cannot overwrite the
  session, API-key, or master-password variables used to reach the vault.
- **Child processes**: Hermes strips `BW_SESSION` from every spawned child
  (terminal tool, subprocesses). It strips `BW_CLIENTSECRET` and
  `BW_MASTER_PASSWORD` too, because `setup --auto-unlock` writes
  `client_secret_env` / `master_password_env` into `config.yaml` (Hermes
  withholds any var a `*_secret_env` / `*_password_env` field names). If
  those fields are missing, `fetch` and `status` warn. `BW_CLIENTID` is an
  identifier, not a secret, and is not stripped.
- The master password is passed to `bw unlock --passwordenv` verbatim;
  leading or trailing spaces are kept.
- Empty custom-field values are skipped with a warning, so an empty vault
  field cannot erase a working credential even when overrides are enabled.
- Item names and IDs beginning with `-` are rejected because current `bw`
  treats them as options and rejects the usual `--` option terminator.
- Current Hermes re-runs secret-source loading after plugin discovery, so a
  newly discovered plugin can contribute secrets to the same invocation.
- On a cache miss, the plugin runs native `bw sync` before `bw get item`,
  unless the CLI state synced less than `sync_interval_seconds` ago (300 s by
  default, read locally from `bw status`). A repeated startup or the
  post-discovery reload therefore skips the network round-trip, and local
  data is never older than that interval. A failed sync fails the source
  fetch rather than applying stale local-vault data, so a host that has been
  offline for longer than the interval still fails closed. Set `0` to sync on
  every fetch. A positive plaintext cache TTL defers both operations until
  that cache entry expires; the default TTL is zero.
- Failures (missing binary, expired session, unknown item) never block
  startup — they surface as one-line warnings with a machine-readable
  error kind.
- Plaintext caching is disabled by default. Setting a positive TTL enables an
  in-process cache plus `$HERMES_HOME/cache/vaultwarden_cache.json` (atomic
  mode `0600`, keyed on a session fingerprint; the token itself is not
  written).

## Tests

```bash
HERMES_AGENT_SRC=~/Code/hermes-agent \
  uv run --with pytest --with rich --with pyyaml pytest tests/ -v
```

`HERMES_AGENT_SRC` must point at a hermes-agent checkout that includes
the `SecretSource` interface (post-#59498).  The suite is hermetic (no
real vault, subprocess mocked) and includes the upstream
`SecretSourceConformance` kit.
