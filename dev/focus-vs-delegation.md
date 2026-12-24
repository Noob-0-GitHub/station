# Focus vs. delegated agents

2026-12-22 · Parked design alternative, not a roadmap or runtime contract.

Anthony's decision: keep the original Focus system for now. Do not reinterpret existing threads, implement the proposed Focus redesign, or start parallel workers. Preserve the alternative for a later design review. Hook and scheduling UX can be considered independently.

## Two different intentions

**Focus — “I want to do this myself.”** The resident changes what they are paying attention to, not who they are. They can put a book down, work on something else, and return to the same page. A separate conversation need not imply a separate actor. Removing the resident's identity from every reading or writing thread would defeat the original purpose.

**Delegation — “I want someone else to do this for me.”** The resident is an agent using Station as a user would use Codex. In this alternative, `main` is the User: the decision-maker who chooses goals. Children and grandchildren are Agents: workers assigned tasks, not additional residents. Handing off a bibliography check need not stop the User from reading. Asynchronous work would let the User continue; actual parallelism would be an optional execution policy, not a requirement for delegation.

## Ideas worth retaining for the alternative

- Give each worker an explicit role, ID, ancestry, goal, model and authority. Provide shared Station rules and a worker prompt, not the User's identity, personal Board or automatic private recall. Pass an explicit brief and optionally the last N complete turns (default zero), labeled as parent context. Prompt separation alone does not isolate files.
- Let workers checkpoint, ask a parent to decide, and return a handoff. Pair their account with a bounded, independently collected activity summary by default. Allow drill-down into descendant work, Git-style file changes including deletions, sensitive actions, errors, elapsed and active time, and cost. Distinguish observed, inferred and unknown activity. Preserve original ancestry after closure.
- Before concurrency, decide how to bound nested work, charge shared budgets, cancel descendants, avoid conflicting writes, deliver results while the User sleeps, and recover interrupted actions without duplicate sends. A worker finishing must not silently take over the User's active conversation.

## An unresolved third possibility

Keep Focus as the User's own attention and add delegation separately. A reading Focus could own a research task without becoming its worker. Returning to a bookmark and receiving a worker's report are different operations. This is a proposal, not a selected architecture.

When revisiting, compare the same scenario under both designs: the resident reads, asks for a citation check, switches to another activity, and later returns. Who was reading? Who was checking? Who may act, who receives the result, and what survives interruption? Decide those semantics before choosing a thread tree or scheduler.
