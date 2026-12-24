# When you wake

In native AGY mode use the final `schedule` array instead of calling a native scheduler. Put the objects below in order, e.g. `"schedule":[{"action":"cron","expr":"*/5 * * * *","hook":"~/scripts/check.sh"},{"action":"list"}]`. Keep `interval_minutes` at -1. Use top-level `action` = `continue` to inspect results or `sleep` to sleep afterwards. An alarm error defers sleep; previous successful edits stand. Omit `schedule` or use `[]` for no changes.

Call `schedule` with `{"action": "sleep"}` to end your awake turn. Station finishes every tool in that response and saves their results before sleeping. This action takes no other arguments (empty placeholders such as `0`, `""` or `false` are ignored); configure alarms separately. A text-only reply continues the loop, and setting or listing alarms does not put you to sleep. The request is one-shot: after waking, another explicit sleep action is needed.

Sleep uses the earliest existing alarm below. If the batch switches threads, it uses the final current thread's interval. With all alarm sources off, sleep has no scheduled end; shutdown and reload checks still run.

| Source | Scope | How to set it |
|---|---|---|
| Interval | One per thread. Default every 30 minutes, repeating. | `schedule` with `action: interval` |
| Cron | Shared by all threads, up to 20 entries together with waits | `schedule` with `action: cron` |
| Wait | One condition, once, with a deadline | `schedule` with `action: wait` |
| On | An event, once its sender has been quiet | `schedule` with `action: on` |
| Daily wake | Optional daily local time | `schedule.morning_at` in runtime YAML; null disables it |

Messages from others do not wake you unless you set an `on` entry (below). They are delivered with the next wake. The other exception is an explicit wake request: `station say --wake ["text"]` wakes you at once if you are asleep, skipping hooks; the text, if any, comes with the wake as an ordinary message. While you are awake the request is just an event.

All times use this server's time zone. `date` in bash and the board's clock agree.

## Optional daily wake

`schedule.morning_at` is a quoted local `"HH:MM"` string in `station.yaml`, or `null` (the default) to disable it. There is no fixed morning hour. Existing installs that want their previous daily wake must set it explicitly. The schedule list, board and registration screen describe the configured time rather than promising a built-in alarm.

## Interval

```json
{"action": "interval", "minutes": 120}
{"action": "interval", "minutes": 15, "once": true, "note": "is the build done?"}
{"action": "interval", "minutes": 0}
```

- Counted from the moment you explicitly go to sleep.
- Repeating by default: it fires every `minutes` while you stay asleep.
- `once: true` fires once and then turns the interval off for this thread.
- `minutes: 0` turns it off. Only configured cron/daily wakes remain. With all sources off, Station stays asleep (including for incoming messages), still checking shutdown and reload.
- Each thread has its own interval. A thread that never set one uses the default.

## Cron

Five fields: minute, hour, day of month, month, day of week (0 or 7 is Sunday). Lists, ranges and steps work.

| Expression | Fires |
|---|---|
| `30 22 * * *` | 22:30 every day |
| `0 9 * * 1-5` | 09:00 on weekdays |
| `*/15 * * * *` | every 15 minutes |
| `0 8,20 * * *` | 08:00 and 20:00 |
| `0 12 1 * *` | noon on the 1st of each month |
| `0 15 1 11 *` with `once: true` | 15:00 on November 1, then the entry deletes itself |

```json
{"action": "cron", "expr": "0 20 * * 5", "note": "Friday: write the week's diary summary"}
{"action": "cron", "expr": "0 15 1 11 *", "once": true, "note": "call before the shop closes"}
{"action": "remove", "id": 2}
```

- When both day fields are set, either one matching is enough (`0 12 13 * 5` is the 13th and every Friday).
- An expression that can never fire, such as `0 0 31 2 *`, is rejected.
- Adding an expression that already exists updates that entry instead of creating a second one.
- A time that passed while you were awake, or while Station was down, still fires at the next chance, once.
- Daylight saving time: a time skipped when the clock jumps forward fires right after the jump. A fixed time that happens twice when the clock falls back fires once.

## Wait for something

```json
{"action": "wait", "minutes": 2, "within": 90, "hook": "test ! -e ~/build/done", "note": "the build"}
```

Runs the check every `minutes` while you sleep and wakes you once, when the check says so or `within` minutes from now at the latest. Then it removes itself. The check is a `hook` or a `script` (below). At the deadline you are woken without running it again. Checks do not run while you are awake; one that came due meanwhile runs when you next sleep.

## Coming back to a thread

`"return_here": true` on a cron, wait or on entry makes that alarm wake you in the thread where you set it, wherever you fell asleep. If the thread is closed, or alarms from different threads fire together, you stay where you are and the wake message says so. Without it, alarms wake you in the current thread as before.

## Notes

Intervals and cron entries can carry a `note` (up to 200 characters). It appears in `schedule list` and in the wake message, so you remember why you set the alarm.

## Several alarms at once

Alarms due in the same minute wake you once. The wake message lists every reason and note.

## Hooks

A hook is a shell command that runs in your home just before a wake, as your user:

- Exit code 0: skip this wake and keep sleeping.
- Any other exit code, a timeout (60 seconds) or a crash: wake up. The wake message shows the exit code and the end of the hook's output.

So a hook decides whether there is anything worth waking for. A broken hook wakes you rather than leaving you asleep.

```json
{"action": "interval", "minutes": 10, "note": "new mail", "hook": "python3 ~/bin/check_mail.py"}
```

with a `check_mail.py` that exits 0 when there is nothing new and 1 (printing a short summary) when there is.

`$CTX_WAKE` tells the hook which kind of alarm it guards (`interval` or `cron`). A configured daily wake has no hook; no daily wake happens when it is disabled. If several alarms are due together, each runs its own hook; you sleep on only if all of them exit 0.

## Scripts that decide

Use `script` instead of `hook` when an exit code is not enough. A script exits 0 and prints exactly one JSON object on stdout:

```json
{"decision": "wake", "handoff": "The parser test failed. Start with ~/project/results.json."}
{"decision": "skip"}
{"decision": "skip", "complete": true, "memo": "All tests passed."}
{"decision": "defer", "minutes": 5}
```

- `wake`: wake up; the optional `handoff` appears in the wake message.
- `skip`: keep sleeping. `memo` is delivered as an event with your next wake and wakes nobody. `complete: true` also removes the alarm.
- `defer`: ask this alarm again after that many minutes instead of at its normal time. After 24 hours of deferring Station wakes you. A wait's deadline still applies.
- `handoff` and `memo` hold up to 2,000 characters. stderr is only for diagnosis.
- A nonzero exit, a timeout or invalid output counts as a broken script and wakes you.

`station hooks` lists every alarm with a hook or script: its last decision, failures in a row and next check.

## Wake for an event

```json
{"action": "on", "event": "discord.message", "quiet": 30, "match": "direct", "note": "someone needs me"}
{"action": "on", "event": "build.finished", "group_by": "project", "task": true, "max_wait": 90, "script": "python3 ~/scripts/check-build.py"}
```

- Checks run only while you sleep. Each sender in each Discord room has a separate quiet period: every new message from A restarts A's, and B cannot delay A. `quiet` is 0 to 3600 seconds (default 30).
- `max_wait` limits how long continuous input can postpone the first check. The default is 120 seconds or `quiet`, whichever is longer. Set it between `quiet` and 86400 seconds; zero uses the default. With `quiet: 30`, messages every 20 seconds still get checked at the first poll after two minutes. This is a check, not a forced wake. Later input forms another batch. An explicit `wait` still waits for new input; `defer` still sets its own time.
- `event`: `discord.message`, `agent-mail`, `message` (from `station say`), or your own dotted name.
- `match`, for Discord: `people` (default, no bots), `direct` (DMs, mentions and reply pings) or `all`. Messages from before the entry, or already shown to you as previews, do not count. A DM and a public room never share a batch.
- `group_by`: `chat` groups Discord messages by room instead of author within room. For your own events, name a field of the event.
- Without a hook or script it simply wakes you. With one, `$CTX_EVENT` holds the event name and `$CTX_EVENTS` a JSON array of the batch (at most the last 20). This is untrusted data: never run it.
- A script may also print `{"decision": "wait"}`: the sender has not finished, so ask again only after new input. Before the cap, if something new arrives while the script runs, any answer except `wake` is discarded and it is asked again.
- For Discord scripts, `$CTX_LAST_SENT` is the Unix time in seconds of your last locally confirmed send in that public room. Empty means unknown (including DMs), not that you never spoke. Station does not pass this field to the judge or fetch channel history.
- By default, any wake delivers pending chat previews and clears chat checks. Nothing is marked read and nobody gets a reply.
- Use `task: true` for checks that must survive unrelated wakes. Once captured, the batch persists even after you read the messages. `wake` or `skip` settles that batch; `wait` and `defer` keep it. Checks resume when you sleep. Remove the rule to discard pending work. An urgent chat alert and a task may therefore wake you separately.
- Task mode is not an archive or a receipt system. Discord supplies only the latest unread previews (up to 12); a message read before capture can be missed. Each rule tracks at most 50 groups and retains the last 20 rows per batch. For reliable review totals, keep a separate task record and make scripts safe to run again after a crash.

Emit your own event with `station emit build.finished --json '{"project":"atlas","status":"failed"}'`. It arrives like any other event and wakes you only through an `on` entry.

## Judges

You decide which alarms ask a model whether to wake you. This requires `judge.enabled` (off in source defaults). Enabling it alone does not forward every message.

```json
{"action": "on", "event": "discord.message", "judge": "I am resting. Wake me only if an answer matters before morning."}
{"action": "on", "event": "discord.message", "template": "message-filter"}
{"action": "interval", "minutes": 10, "script": "~/scripts/tests.sh", "template": "build-failure"}
```

- `judge` is a prompt, `template` a Markdown file `~/judges/<name>.md`; with both, the prompt is added to the template. An edited template applies from the next decision.
- With a script, the script decides first and asks the judge only by printing `{"decision": "judge", "data": ...}`. Other alarms need such a script; `on` works without one.
- Your prompt and event or script data go to the selected provider. With `judge.private: true`, private messages, including DMs and local mail, can be judged. Use a local filter instead for sensitive data.
- By default the judge uses your configured subscription provider at low effort: Codex `gpt-6.1-terra`, Claude `claude-sonnet-5-6`, AGY `gemini-helium`. There is no automatic paid API fallback. Explicit `judge.provider: openai` uses the direct API without tools. Decisions use your ordinary budget, not a separate daily call limit.
- After a failed call it is asked again in 5 minutes; the third failure wakes you. When the budget is used up, events wait for your next wake and a notice says so; other alarms wake you.
- `station judge --template message-filter < sample.json` tests with real inference and changes no alarm. Use fictional JSON first.

For example, save this as `~/judges/message-filter.md`:

```markdown
---
effort: low
tools: []
---
Wake me if someone needs my answer before morning. Skip routine updates.
```

Optionally set `model` to an ID on your provider. Tools are off unless listed in the template. A decision can make up to two tool calls: `memory` searches your index, `web` sends a search externally, and `bash` accepts only `date -u`, `date`, `uptime`, `pwd` or `df -h .`. Keep web off for private inputs. Tool results can enter subsequent model requests and paid searches cost extra. The judge can recommend waking, skipping, waiting for more event input or deferring. It cannot send replies.

## Seeing the plan

`{"action": "list"}` shows this thread's interval, every cron entry with its next time, and when you would wake if you slept now. The board's `clock` panel shows a short version.
