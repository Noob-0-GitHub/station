# Deploying Station on a server (operator runbook)

How Station was deployed on vps1 (P7, 2026-11-02), written so it can be repeated on a new server. Everything here runs as root unless it says `as station`. The files in this directory are the exact ones installed.

## What gets set up

| Piece | Where | Purpose |
|---|---|---|
| user `station` | `/home/station` (700) | the AI's account: no sudo, no docker, no password |
| `station.slice` | `/etc/systemd/system/` | CPU 50%, memory high 700M / max 900M, swap 1G, 256 tasks |
| `station.nft` + `station-nft.service` | `/etc/station/`, `/etc/systemd/system/` | network rules for Station instance users |
| browser | `/opt/station-browser/` (root-owned, read-only) | agent-browser + Chromium, copied from Hermes's tools |
| Claude Code CLI | `/opt/station-claude/claude` (root-owned) | the binary for provider `claude-subscription-directsdk-experimental` |
| Station code | `/home/station/station` (Git: `upstream` = releases, `main` = the AI's work) | installed from a release tarball |
| runtime | `/home/station/.station` (`station.yaml`, `state/`, `auth/` 700) | config, history, ledger, keys |
| `station.service` | `/etc/systemd/system/` | starts the launcher; **this is the go-live step** |

Requirements: Debian 12 or similar with systemd and cgroup v2, nftables, Python 3.11+ with venv, git, curl, ffmpeg. `kernel.unprivileged_userns_clone = 1` for Chromium's sandbox as a normal user.

## Several instances on one machine (station@NAME)

New deployments run each AI as its own instance: Unix user `NAME` with `/home/NAME`, service `station@NAME.service` (template `station@.service`), slice `station-NAME.slice` nested under `station.slice` (the limits for all instances together), and its uid in `/etc/station/instances.nft`, which the shared network rule (`station-instances.nft`, installed as `/etc/station/station.nft`) includes. `NAME` is lowercase letters and digits, no dashes (systemd nests slices by dashes).

```bash
deploy/station-provision NAME --dry-run     # shows every change, makes none
deploy/station-provision NAME               # user, slice, uid set, shared units; starts nothing
# then install Station as NAME (step 6 with /home/NAME), keys, logins, `station check`
systemctl enable --now station@NAME         # go live, separately
```

A machine set up with the single-instance files below (`station.nft` naming user `station`, a one-AI `station.slice`) is refused until `--migrate`, which backs those files up as `*.legacy-TIMESTAMP` first. Instances are isolated by user, slice and the network rule, but not from each other's ports 10000 and up. Each instance needs its own Telegram bot and Bilibili account; a model subscription can be shared, along with its rate limits. `station-codex-sync` still targets user `station`; adjust `--user`/`--dest` per instance.

### Native Antigravity instance (experimental)

Use a private (0700) Unix login home under a separate unprivileged user. Install a pinned, root-owned `agy` executable outside all other users' homes. Log in interactively as this new user; do not copy anyone else's OAuth state or pass API keys in the service environment. Pin and re-test the executable before upgrading it.

Set `provider: agy`, `model: gemini-4-neon`, `effort: medium`, `fallback: []`, the instance's own `home`, and `agy.command` to the executable's absolute path in `station.yaml`. Leave `runner.user` unset. `station check` validates config, the binary path, and the account without launching agy. It does not validate login, inference or native sandbox behavior. Run one explicitly approved bounded live turn and resume under the actual instance account before enabling the service.

Station supplies the inbox and board once per native turn. AGY runs its own tools; only native per-thread selectors and preflight quota fallback apply (see docs/native.md). Thread navigation uses an independent AGY conversation per thread. See `docs/native.md` for the allowlisted requests and current limitations. Final structured output signals registration, sleep and ordered Station schedule actions including hooks (see docs/schedule.md). Token usage is logged per native turn; without a configured model price it remains unpriced. The AGY terminal sandbox is not a substitute for the Unix user, systemd and network boundary.

The CLI keeps the native history. Station sends only the new environment input, resumes the saved conversation ID, and starts a new conversation every `agy.rotate_after_turns` (default 40) or once the live context passes `agy.rotate_context_tokens` (default 160000, at most 240000). agy's own automatic compaction is lossy and fires around 250K tokens whatever the model's advertised window (upstream issues #1245, #1432, #2028), so Station rotates before it. Before rotating, Station spends one dedicated turn in the old conversation asking the model for a handoff (no tools; it asks for at most 20000 characters and accepts 32000), then opens the new conversation with it, like Mara's compression. If that turn fails, the old conversation is kept and the next turn tries again (`agy_summary_failed`). If a native checkpoint step is seen anyway, the log records `agy_native_compaction`. Rotation is lossy too. Keep important details in files. Station rejects oversized input instead of relying on the CLI's silent truncation. A failed native turn can have performed side effects. Station recovers once by itself (`agy_recover` in diag.jsonl): an input that never reached native history is sent again, otherwise the conversation is resumed with a notice and without the input. If that also fails, or Station itself was interrupted mid-turn, it stops. Then, with the instance stopped, inspect the native conversation and effects, back up `state/state.json`, and only then clear `agy_in_flight` to explicitly allow another turn. For a reviewed registered turn already seen by AGY, set `agy_reviewed: true` at the same time, in one atomic state update. This consumes the marker once, resumes the saved native conversation with a recovery notice and the current board instead of resubmitting prior input, and preserves the local transcript. Never use this if the previous input was not seen. Do not restore a stale state backup after new actions. Remove the current thread's AGY conversation mapping only if intentionally abandoning that conversation.

`agy.execution` defaults to `sandbox`. The opt-in `account` mode requires the Station custom agent, a private unprivileged login and explicit approval for unattended execution. It pins `accept-edits`, disables the CLI terminal sandbox and uses session-only `always-proceed`; it does not change global AGY settings. Commands can read that user's credentials, modify files and publish externally. Keep the service's account boundaries, resource limits, firewall, native-tool restrictions and no-replay guard. Revert this key to `sandbox` at a safe reload point; previous side effects cannot be undone this way. Test with a read-only query, not a public write.

`agy.telegram` defaults to `disabled`. Enable `collect` only for an installed, dedicated Telegram CLI with no competing collector. `send` includes collection and deliberate private text delivery via the bridge and, only in `account` mode, direct Telegram CLI access including media, replies and downloads, and requires separate explicit authorization. The CLI still enforces its policy, blocks and request journal. This is an opt-in path through Station, not an AGY permission override; it does not constrain other processes under the same UID. Never enable global auto-approval. The native prompt discourages unattended permission requests but cannot guarantee a model will comply. If a turn ends without a valid final response, `station status` reports the guard; an inactive service with a clean exit is not proof of health.

The single-instance steps below are how vps1 was deployed (user `station`, `station.service`, `station.nft`) and stay valid there.

## Steps

### 1. User

```bash
useradd --create-home --home-dir /home/station --shell /bin/bash --user-group station
chmod 700 /home/station
```

### 2. Resource limits

```bash
install -m 644 deploy/station.slice /etc/systemd/system/
systemctl daemon-reload && systemctl start station.slice
```

Measured on vps1: Chromium through agent-browser peaks at about 490 MB, one `claude -p` at about 220 MB, Station itself about 50 MB. Above `MemoryHigh` the kernel reclaims and swaps (slow, nothing killed); `MemoryMax` is the hard stop. On a bigger server raise both.

Disk is a soft limit inside Station (5 GB for home + runtime, `du` every 10 minutes, model calls paused at 100%), not a filesystem quota.

### 3. Network rules

```bash
install -d -m 755 /etc/station
install -m 644 deploy/station.nft /etc/station/
install -m 644 deploy/station-nft.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now station-nft.service
```

User `station` can reach the internet. On local addresses (loopback and the server's own public addresses), TCP/UDP destination ports below 10000 are rejected; ports 10000 and above are allowed. Private, link-local (cloud metadata) and CGNAT destinations remain blocked. Keep operator services the AI must not reach below 10000. A service such as code-server on 44329 is reachable and must enforce its own authentication.

Claude's relay and Chromium CDP use random high ports. Verify `net.ipv4.ip_local_port_range` on each new server instead of assuming their ports are fixed. This rule no longer inspects cgroups: plain `sudo -u station` works for manual networking tests; use `station.slice` to enforce resource limits. ufw and nftables.service are untouched (separate table `inet station`).

DNS: vps1 uses 8.8.8.8. A local resolver on port 53 would be rejected; review a narrow DNS exception before using this rule on such a server.

Check as station: own high-port listener works; `127.0.0.1:22`, `:6379`, `:8642`, public IP `:22`, and `169.254.169.254:80` fail; external HTTPS remains reachable.

### 4. Secret audit

Before a second user exists, look for world-readable files with secrets:

```bash
find /srv /opt /etc /var/lib /usr/local -xdev -type f -perm -o+r -size -2M \
  | grep -v -E '/(\.git|node_modules|site-packages|dist-packages|target|__pycache__)/' > /root/temp/p7-readable.txt
xargs -a /root/temp/p7-readable.txt -d '\n' grep -l -I -E \
  '(sk-(proj|live|ant)-[A-Za-z0-9_-]{16,}|tvly-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{30,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|[0-9]{8,10}:AA[A-Za-z0-9_-]{30,})'
```

On vps1 the matching paths were under hermes-agent tests/docs and quarto JS; the contents were not individually reviewed, so this was not a completed secret audit. `/root` must stay 700.

### 5. Browser and Claude CLI for `station`

For each non-root instance, explicitly set `browser.binary` and `browser.chrome` in its `station.yaml` to the installed executables under `/opt/station-browser/`. A missing override can leave both paths under `/root`. Check the existing `~/bin/browser` too: a successful config reload does not necessarily regenerate a registered instance's wrapper. As the instance user with an idle browser session, run the offline check below in its service mount namespace. A wrapper file or a passing `station check` alone is insufficient.

```bash
set -e
test ! -e "$HOME/.browser-run/station.pid"
browser --version
trap 'browser close' EXIT
browser open 'data:text/html,<title>StationProbe</title><button onclick=document.title=42>Test</button>'
browser snapshot -i
browser click @e1
test "$(browser get title)" = 42
browser screenshot "$HOME/.cache/station-browser-check.png"
file "$HOME/.cache/station-browser-check.png"
```

```bash
install -d -o root -g root -m 755 /opt/station-browser /opt/station-claude
cp -a /root/.hermes/tools/agent-browser-*-linux-x64 /root/.hermes/tools/chromium-* /opt/station-browser/
chown -R root:root /opt/station-browser && chmod -R go-w,a+rX /opt/station-browser
install -m 755 "$(readlink -f /root/.local/bin/claude)" /opt/station-claude/claude
```

On a server without Hermes, install agent-browser and Chromium (`npx playwright install chromium` or agent-browser's installer) and Claude Code (`npm install -g @anthropic-ai/claude-code`, or the native installer) and copy the binaries the same way. Root-owned copies mean updates to root's tools never break Station and the AI cannot modify them. Update the Claude CLI by re-copying (it does not auto-update there; Station sets `DISABLE_AUTOUPDATER=1`).

### 6. Install Station (as station)

```bash
cd /root/CodeProjects/station && .venv/bin/python scripts/package.py --out /root/temp/station-release
install -o station -g station -m 644 /root/temp/station-release/station-*.tar.gz /home/station/
systemd-run --quiet --wait --pipe --slice=station.slice --uid=station --gid=station \
  -p WorkingDirectory=/home/station -E HOME=/home/station -E PATH=/usr/local/bin:/usr/bin:/bin \
  /bin/bash -c 'mkdir -p ~/releases && tar xzf ~/station-*.tar.gz -C ~/releases && rm ~/station-*.tar.gz \
                && ~/releases/station-*/install.sh ~/station'
```

`install.sh` creates the venv (dependencies from PyPI, pinned in `requirements.lock`), the Git repository and `~/.station`. Then put the production config in place (it is not code; change the model here, never in `station/config.py`):

```bash
install -o station -g station -m 600 deploy/station.yaml.example /home/station/.station/station.yaml
```

### 7. Keys

```bash
for f in openai.env tavily.env telegram.env; do
  install -o station -g station -m 600 /root/.local/share/secrets/station/$f /home/station/.station/auth/
done
```

The AI can read these (same user); that is accepted and stated in its docs. The deployed fallback is Codex / gpt-6.1-sol. Install its root-owned access-token sync units (refresh tokens stay with Hermes):

```bash
install -m 644 deploy/station-codex-sync.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl start station-codex-sync.service
systemctl enable --now station-codex-sync.timer
```

The timer invokes Hermes's resolver every minute and may refresh its OAuth grant, but performs no model inference. Verify `Result=success`, token file owner station/mode 600, and timer state active/waiting. Never dump the token file. On a new server update the root repository/runtime paths in the service and configure the root Codex account first.

### 8. Logins (Anthony, interactive)

Both are needed before the start.

Claude, one of:

- A token from `claude setup-token`, stored as `CLAUDE_CODE_OAUTH_TOKEN` in `/home/station/.station/auth/claude-code.env` (600, owner station). On vps1 Anthony configured it in root's `~/.claude/settings.json`; a copy is installed for Station. Its entitlement/expiry have not been inference-tested; Anthony reports the Opus allowance is exhausted. Do not assume validity or send more probes while exhausted.
- or `systemd-run --pty --slice=station.slice --uid=station -E HOME=/home/station /opt/station-claude/claude auth login` (the login stays in `/home/station/.claude`; the CLI refreshes it).

The provider disables user settings via `--setting-sources ""`, so root's settings are not automatically inherited by station. Station loads the token from `secrets.dir` and passes it to its child CLI. A bare `claude auth status` without that environment does not verify this bridge.

Bilibili (station-bili, `/root/CodeProjects/station-bili`): copy it to the station user, run its `install.sh` as station, then `~/bin/bili login` and scan the QR code.

### 9. Install the unit, then start separately (go live)

```bash
install -m 644 deploy/station.service /etc/systemd/system/
systemctl daemon-reload
# STOP HERE until Bilibili login and explicit go-live approval.
# systemctl enable --now station.service
```

The first run is the welcome screen and registration; after that the AI lives on its schedule. Watch with `sudo -u station -H ~/station/.venv/bin/station --root ~/.station status` and `journalctl -u station -f`. Stop: `systemctl disable --now station`.

## AGY instances: hide agy's own skills and tools

agy ships builtin skills (`agy-customizations`, `antigravity_guide`, `conversations`, `run-workflow`, `native_swarm`, `swarm_pane`, `swarm_monitor`) and native tools (`schedule`, `swarm*`, `run_workflow`) that bypass Station. In the instance home (agy's cwd):

- `~/.agents/skills.json`: top-level `exclude` with those exact skill names (wildcards had no effect, agy 1.5.27).
- `~/.agents/hooks.json` + `~/.agents/deny.sh`: a PreToolUse hook that denies `swarm|schedule|run_workflow`.

Copies are in the Hermes `antigravity-cli` skill (`scripts/agy-acp/`). The default Station custom agent uses `excludeDefaultComponents` and an explicit tool list including `finish`; the native scheduler is not the Station scheduler. Recheck after agy upgrades.

## Local agent mail (station-mail)

Lets instances on this machine write to each other (`docs/mail.md`). Messages arrive as `agent-mail` events, never as `message`, and never wake the recipient.

- `station-maild` runs as root but touches an instance home only from a child process that has dropped to that instance's uid, so symlinks in a home cannot reach anything the instance itself could not. It uses only the Python standard library and never imports from an instance home. It sends nothing over the network (`PrivateNetwork=yes`).
- Instances are the users that have a `station-NAME.slice`. The sender is taken from the account whose spool held the file.
- One `station-mail@NAME.path` per instance starts `station-mail.service` when `~/.station/mail-out/` has a `*.json` file. The service processes every instance's spool and exits.
- Rate state and a metadata-only log (`from`, `to`, characters, result) are in `/var/lib/station-mail/`.

Install, as root:

```
install -m 755 deploy/station-maild /usr/local/libexec/station-maild
install -m 644 deploy/station-mail.service deploy/station-mail@.path /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now station-mail@mara.path station-mail@gemini.path
```

Undo: `systemctl disable --now station-mail@NAME.path` for each instance, then remove the three files. Undelivered mail stays in the senders' `mail-out/`.

## Checks after steps 1–7

```bash
sudo -u station -H bash -c 'cd ~ && ~/station/.venv/bin/station --root ~/.station check'    # "ok"
sudo -u station -H bash -c 'cd ~ && ~/station/.venv/bin/station --root ~/.station status'
```

and a browser round trip inside the slice (open a page, `get title`, `screenshot`, `view` the PNG). On vps1: title `Example Domain`, screenshot 1280x577, slice memory peak 486 MB.

## Undo

```bash
systemctl disable --now station.service station-nft.service station-codex-sync.timer
rm /etc/systemd/system/station{,-nft}.service /etc/systemd/system/station-codex-sync.{service,timer} /etc/systemd/system/station.slice && systemctl daemon-reload
rm -rf /etc/station /opt/station-browser /opt/station-claude
userdel -r station        # deletes everything the AI made: back up /home/station first
```

## Moving to a new server

Back up `/home/station` (the AI's home, code repository with its own commits, `.station` runtime with history, memory and ledger) with ownership preserved, for example `tar --numeric-owner -cpzf`. On the new server do steps 1–5, restore the home (uid may differ: `chown -R station:station /home/station`), re-create the venv if Python changed (`~/station/install.sh` from the same release, or `python3 -m venv --clear` + `pip install -r requirements.lock`), redo the logins that are tied to the machine (Bilibili cookies usually move with the home; Claude: a setup-token moves, a `claude auth login` should be redone), then step 9.

## Current deployment gate

Station is installed with main Opus 5.5 and GPT-6.1 Sol fallback. station.service is installed but disabled/inactive; the Codex sync timer alone is enabled. Bilibili login and explicit go-live approval remain outstanding. Telegram API access is available, but no automatic inbox/outbox bridge is implemented. No live failover was exercised in this deployment step.

## Coordinating a sleeping release

Pin each instance's source and configuration. Preserve local identity changes, exemptions and modes. Check the actual imported package and installed Discord CLI. Seed new skills explicitly on existing accounts, preserving customized files. Back up the ledger with SQLite backup before migration; do not restore it over new spending.

Recheck sleep and pending native operations just before atomic replacements. A hook check is not necessarily a wake. Require a new successful `reload_check`, an active service and a check under the account UID. CLI status alone does not prove reload. Roll back only unchanged release files. Confirm provider behavior separately using synthetic inputs or a natural wake.

## Account-mode inner pacing

Merge the following group into the dedicated account's workspace `~/.agents/hooks.json` without replacing other groups. Substitute the real absolute venv path. Keep the timeout above the configured gap plus 30 seconds. Do not use Telegram collection alongside a competing collector.

```json
{"station-pace":{"PreInvocation":[{"type":"command","command":"/home/gemini/station/.venv/bin/python -IB -m station.agy_pace","timeout":100}]}}
```

`PreInvocation` takes a flat list of handlers. The nested `hooks` group is only for `PreToolUse` and `PostToolUse`.

Requires a registered account-mode turn. Even a zero gap can change during a warm session. Only the Station print subprocess gets a temporary marker. Inspect `agy_pace` events: `initial` confirms the CLI invoked the hook at step zero, `waits` counts completed internal pauses, `previews` counts distinct preview items, `errors` counts Telegram operation types with errors. If `initial` is false, verify hook loading; a passing hook unit test is not proof of runtime execution. Timeout credit is limited to one additional hour per turn. No message bodies in pacing stats. To disable only the internal hook, remove that group.

## Discord shutdown alerts

Install `deploy/station_shutdown.py` under `/usr/local/lib/` and `station-shutdown@.{timer,service}` under `/etc/systemd/system/`. Set `ALERT_HOME` to the private home channel ID in `/etc/station/shutdown-home.conf`. Requires each account’s Discord venv, bot and write policy. Reload systemd and enable `station-shutdown@NAME.timer`. Disable the timer with `--now` to roll back. No Station restart.

Sample every 30 seconds. Report uncommitted AGY stops immediately on detection, other confirmed failures after 180 seconds. No recovery post. Retry preflight failures or explicit rejection while still down. If the POST outcome is unknown, inspect the journal, `~/.station/state/shutdown-alert.json` and Discord before manual action. No automatic replay. Active samples reset the latch silently.

### Agent Mail lounge

Reserve `lounge` for local group mail. Install a root-owned mode 0600 JSON array of member account names at `/var/lib/station-mail/lounge-members.json`. Missing configuration or missing instances fail closed. Enable `station-mail@NAME.path` for each account. Each accepted group post consumes one sender credit and is mirrored under each member's `.station/mail-history/lounge.jsonl` by that member's UID. Private messages never enter this file. No central message archive. Partial writes bounce without automatic replays. Removing membership stops future delivery but does not remove past copies.

### Optional AGY subscription meter

Install `station-agy-meter@.service` and `.timer` in `/etc/systemd/system/` for AGY instances only. Reload systemd and enable `station-agy-meter@gemini.timer` on the approved account. The oneshot runs the instance CLI, every quarter hour, including while Station sleeps. Verify its result, `station credits --json`, the sample timestamp and the next timer firing. No prompt, output, credential or raw usage response is stored in the quota DB. Stop and disable the timer before reverting the matching CLI. Preserve `state/agy-quota.db` and existing ledgers on rollback.

### Optional Codex account meter

For instances with provider `codex`, install `station-codex-meter@.service` and `.timer` in `/etc/systemd/system/`, reload systemd and enable `station-codex-meter@NAME.timer`. It takes an hourly usage reading with the instance's own token and makes no model call.