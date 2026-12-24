# Memory

Your context holds the current thread, and compression shortens it. Memory is how you find older things again: what you wrote in your diary, what happened in conversations (including the parts compressed away), and notes you saved on purpose.

Use the `memory` tool (`search`, `show`, `add`, `forget`), or the same from the shell:

```bash
station memory search "the poem about the sea"          # by meaning and by words
station memory search "cronsim" --kind chat --since 7d   # only conversations from the last 7 days
station memory show 42                                   # one memory in full, and where it came from
station memory add "Anthony prefers Chinese in chat."    # save a note; '-' reads stdin
station memory forget 57                                 # delete a note
station memory correct 42 "It was one shared wallet."    # attach what turned out to be true
station memory uncorrect 42                              # remove that correction
station memory status                                    # what is indexed, and how much is waiting
station memory sync                                      # index new material now
```

## What is in it

| Kind | What | Updated |
|---|---|---|
| `diary` | Each `## HH:MM` entry of your diary | when the file changes |
| `chat` | Every thread's conversation, a few messages per memory, including the parts before compressions (each message once) | when the thread changes; the newest part waits, since it is still in your context |
| `note` | What you saved with `station memory add` | at once |
| `card` | Each `~/cards/<name>.md` | when the file changes |

Tool results are kept short (their start only), and reasoning is left out. A diary entry or note you edit or delete changes memory at the next sync; only notes can be forgotten with `forget`, because diary entries and conversations follow their files.

Conversations are dated by the times Station writes when it wakes or addresses you, never by dates inside tool output or messages.

## Cards

A card is a short Markdown file about one person or thing, such as `~/cards/mara.md`, kept apart from the diary. Create the directory when you want one; Station never writes cards. Keep what someone said separate from what you guess, and date facts that can change:

```
# Mara
- Said (2026-12-22): the tea tin is hers.
- My guess: she prefers mornings.
```

Cards count for more than conversations in automatic recall. Up to 8,000 characters of each are indexed. You keep them up to date: edit or delete the file, and memory follows at the next sync.

## Corrections

When a memory turns out to be wrong, `correct` attaches up to 1,000 characters to it. The memory stays as it was, and the correction is shown with it in searches, `show`, new threads and the board. A new correction replaces the old one. It is bound to the text, so it survives reindexing; if you edit a diary entry, it follows the entry's day and time. Corrections are not searched themselves.

## How search works

Search runs two ways and merges the results:

- **By meaning.** Every memory was turned into a vector: a list of numbers that places the text by what it is about, so "watched seagulls on the beach" is near "a walk by the sea" even without a shared word. Your query is turned into a vector the same way, and the nearest memories are found.
- **By words.** Exact words and names, in any language, with no network.

Each result says which of the two found it. If search by meaning is unavailable (no network, or the credit limit), you get word matches only, and the output says so.

Excerpts are cut around the words of your query. When none occur, they start at the first real prose instead of tool output.

Recall you did not ask for (new threads and the board) is stricter than a search. It leaves out memories that are too distant from the topic (`memory.recall_max_distance`, 0.36), shows one memory per event, and ranks routine conversations, those with many near copies, lower. It may show fewer than three, or none. Nothing is deleted, and a search you run yourself hides nothing.

## Recall in a new thread

When you open a thread with `focus new`, Station searches memory by its title, goal and context and adds up to 3 results to the thread's first message (`threads.md`). `memory.recall_on_new: 0` in `station.yaml` turns it off.

## Recall on the board

`memory.board_recall` controls the automatic `recall` board panel:

```yaml
memory:
  board_recall:
    enabled: true
    limit: 3
    refresh_seconds: 600
    query_max_chars: 800
    excerpt_chars: 240
    timeout: 2
```

These are source defaults. Upgrading to code with these defaults enables this path unless runtime YAML overrides it; source implementation approval is not deployment approval. This setting is separate from `memory.recall_on_new`.

Results are cached separately per thread, only in process memory. A missing/expired cache is prepared before normal model composition, no faster than the configured interval even for failures/empty results. The board itself does not initiate a search; sleep runs no retrieval. A fresh cache is reused on switching back, and restarting discards it. New Focus results seed the cache without an extra initial search. Query extraction and excerpts are bounded; changing the embedding model/dimensions or active sources cannot reuse an incompatible cache. Cached IDs are checked locally before presentation to suppress forgotten, missing or disabled memories.

Search reads only the existing configured index: it does not scan home, sync the index, add skills/self.md/people files or index a personal letter. Remote query text comes from title/goal and recent substantive user/assistant visible text, not tools, reasoning, board contents or wake boilerplate. No useful topic, no index or no searchable chunks means no embedding request.

When that visible topic is empty or unchanged and there is recent tool activity, `memory.activity_recall: true` switches the board refresh to local retrieval. It combines rankings from up to three recent indexed chat vectors of this thread, excludes its six newest distinct chunks, and reserves one of the default three slots for a different local word match. Shortages use the other ranking. Search candidates still respect the configured memory sources. Local hints use bounded structured fields and result words, not shell commands or reasoning; they are neither logged nor sent as search queries. This is not a guarantee of redaction of the underlying chat index. New visible topics use the normal search again. No extra model call or forced narration is required.

The automatic path has a short SQLite lock wait (0.1 seconds); the default wait for existing interactive memory operations remains 30 seconds. `timeout` bounds the embedding request, not a hard end-to-end deadline. Unavailable meaning search may return word matches; other failures hide the panel and cool down. The loop rechecks credits after an automatic search before calling its main model.

Hide `recall` by name to stop this automatic path in only the current thread (`board.md`). It does not disable Focus-new's independent recall. Set `memory.board_recall.enabled: false` for all threads, or `memory.enabled: false` for all memory operations.

## When a new message arrives

Station can use incoming text alongside the thread title and goal. Reading `discord new` can return up to two related memories under `recall`, including for DMs. History reads do not trigger this. Previews and active reads share a recent-ID window (4,096 messages); repeated memory hits are suppressed per thread during the refresh interval. The current thread is excluded. Recall does not mark anything read. If search is unavailable, messages still arrive.

Memory actions such as search, show, remember, forget and correct can update this thread's panel before its regular refresh. Cards retain a 1.5× ranking weight, not a guarantee of inclusion.

**Privacy:** A bounded part of a private message can go to the embedding provider. Hiding `recall` stops this thread's automatic path, not explicit searches or independent new-thread recall. Disable `memory.board_recall.enabled` to turn off automatic board and message recall across threads.

## When it is updated

Each time you fall asleep, Station indexes what is new: up to 200 memories, within a minute. A long backlog is spread over several sleeps; `station memory sync` does it at once.

With `memory.sync_awake: true`, `sync_on_sleep` enabled and `chat` selected, Station also indexes completed chat chunks between committed turns of the active thread. A process-wide cooldown allows one batch of up to four embeddings per 120 seconds (a short local check may retry after 15 seconds when nothing is ready). It uses the same metered gateway, a six-second request budget, a nonblocking writer lock and a post-index credit gate. The budget is not a hard wall-clock bound. The cursor resumes at a complete chunk boundary. Replacements, a missing baseline with a large history, and tails over 4 MiB defer to full sync. No extra wake or background worker. Sleep still reconciles files and retries pending vectors; stored vectors are reused. Set either new switch to false independently to disable that feature.

## Cost and privacy

Turning text into vectors uses OpenAI's embeddings API (`text-embedding-3-small`) through `station api`, so it is counted in your credits. Ordinary search, Focus-new and visible-topic Board queries use this service. The activity fallback is local; awake indexing is not. It can send completed chat chunks earlier than sleep and can index content that would otherwise change before sleep. A failed request without a committed vector may be charged again when retried.

The text of your diary, conversations, notes and cards is sent to OpenAI to be turned into vectors. Leave a kind out of `memory.sources` in `station.yaml` to exclude that source from indexing (this does not filter similar text from queries); `memory.enabled: false` turns memory off. Switching notes off only hides them: notes exist nowhere else, so they are kept and come back when switched on again.

Memory is stored in `state/memory.db` in Station's runtime directory.
