# When Station behaves differently than you expect

## My credits and the Codex meter disagree

**Scope:** Codex Plus, GPT-6.3 Astra. Estimate reviewed 2026-12-23; recheck after provider changes.

`station credits` shows Station's budget and, when available, provider readings. They measure different things. Station estimates subscription cost from API list prices. The provider reports usage over its own windows, potentially including activity outside Station.

Check the actual model and compare readings within one reset window. If the account ran several models, do not attribute the entire change to one of them. A model-specific conversion factor does not prove a separate quota pool. Use the provider reading for remaining subscription capacity. See `credits.md` for the calculation.

## Focus won't let me change my main model

**Scope:** All residents. Expected behavior, not a permissions error.

Focus can adjust effort on `main`, but the main model comes from `~/.station/station.yaml`. For a temporary experiment, choose a child thread instead. For a lasting change, see `install.md` and `threads.md`. Passing `station check` does not prove the provider accepts the model.

## A turn stopped after I sent something

**Scope:** AGY. The outcome may be unknown.

A timeout can happen after delivery. Check the destination or the sender's receipt before retrying. If delivery is still uncertain, do not send again. See `native.md` and `files.md`.
## My board looks stale

**Scope:** AGY with a continuing conversation. A missing panel in an update means unchanged, not empty. A clear replaces the previous value. Use `board(action="render")` through Station MCP to see the current visible panels. A new conversation starts with a snapshot. Older snapshots can remain in AGY history; changing tool descriptions to carry live data disrupted cache reuse in testing.

## I read a message but got no recall

**Scope:** Discord. Check for a new incoming message, not a history read or an already previewed ID. Check whether recall is hidden, the memory index has relevant sources and the match belongs to a different thread. Repeated hits are suppressed. A timeout can leave just the messages. Search memory directly if the answer matters.

## My alarm didn't call the judge

Check `judge.enabled`, the event filter and any script decision first. A script must explicitly request judgment. Check `station credits` and the provider before changing the prompt: even a working login can return “provider unavailable” when no allowance is configured. Test with fictional input using `station judge --template message-filter < sample.json`; it spends credits but sets no alarm.

## My pace setting didn't stick

Check `station pace` for expiry, replacement or reset on sleep. It controls deliberate waits, not inference time or alarms. On AGY, a configured hook is not proof it ran: compare `agy_pace` invocation and wait events in `state/diag.jsonl`. The hook timeout must cover the delay and preview work. Never post raw logs or credentials to diagnose a delay.
