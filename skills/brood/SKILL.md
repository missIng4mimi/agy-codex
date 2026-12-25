---
name: brood
description: >-
  Context-efficient subagent orchestration for multi-agent workflows
  (collaboration.spawn_agent, followup_task, send_message, list_agents). Use
  whenever decomposing work across subagents, choosing fork_turns ("all" vs
  "none"), deciding whether to reuse or soft-retire existing subagents, or
  recovering subagent context after conversation compaction.
license: MIT
---

# Brood: Context-Efficient Subagent Orchestration

Orchestrate subagents so each agent holds clean, bounded context without burning tokens on redundant parent-history clones, cross-agent sync chatter, or stale overloaded workers.

## 1. Stay a Thin Coordinator

- Keep the main thread focused on architecture, reviewing subagent deliverables, and deciding next dispatches. Quick read-only lookups to answer the user directly are fine, but delegate heavy codebase exploration, builds/tests, iterative tuning, and verification runs to subagents.
- Keeping your own turns lean reduces how often the coordinator thread hits context compaction—and keeps parent history clean when `fork_turns: "all"` is genuinely needed.

## 2. Split by Bounded Ownership & Separate Authors from Verifiers

- **Pack by module closure, never by even labor slicing.** Do not divide one coupled task evenly across several parallel subagents. Ask: *"What bounded module or asset scope lets one subagent finish this entire chain of related tasks?"* Put tasks that read and modify the same module onto a single subagent; parallelize only across non-overlapping file or subsystem boundaries where write collisions are designed out up front.
- **Declare exclusive ownership.** When briefing a subagent, state clearly what files, modules, or assets it owns and what adjacent areas it must not touch.
- **Separate Authors from Verifiers.** Give write ownership of a module to its **Author** subagent. Use dedicated read/test-only **Verifier** subagents to run checks, render comparisons, or audit results independently. A verifier reports defects and measurements back; it never edits the author's files itself.

## 3. Choose `fork_turns` by Purpose (`"all"` vs. `"none"`)

`collaboration.spawn_agent` defaults `fork_turns` to `"all"`, copying your entire conversation into the new subagent. Always choose `fork_turns` deliberately based on why you are spawning the agent:

- **Use `fork_turns: "all"`** when the subagent is directly continuing or branching off active work currently warm in your immediate turns, where inheriting that live context helps it proceed seamlessly.
- **Use `fork_turns: "none"`** whenever any of the following holds:
  1. **Loosely related or orthogonal work**, where your surrounding conversation history is mostly unrelated background.
  2. **Unfamiliar domain or knowledge discovery**, where you do not already hold the full context or concrete how-to yourself and are sending the subagent to investigate code, docs, tools, or behavior directly.
  3. **Heavy workload**, where the subagent will perform extensive multi-step execution, testing, or tuning and benefits from having a clean, roomy context window of its own.
- When using `fork_turns: "none"`, write a clear self-contained brief (goal, owned scope and off-limits areas, key inputs/constraints, and what "done" looks like). Where helpful, take advantage of `fork_turns: "none"` to match `reasoning_effort` to the task's complexity.

## 4. Handoff via Artifact Paths, Never Copy-Paste Relay

- Never act as a clipboard copying or re-summarizing one subagent's lengthy report into messages for another. Have upstream subagents save outputs, configs, or measurements to explicit workspace paths, and pass downstream subagents only those file paths and concise interface facts.
- Respect wakeup semantics: `collaboration.send_message` delivers in-flight notes to a running agent (and will **not** wake an idle agent). Always use `collaboration.followup_task` when an idle subagent needs to start a new turn.

## 5. `<module>_v<gen>_<state>` Naming & Soft Retirement

Codex does not provide a `retire_agent` tool and never frees used `task_name` paths. Name every subagent **`<module>_v<gen>_<state>`** using lowercase letters, digits, and underscores (for example, `skirt_wear_v1_panel_fit` -> `skirt_wear_v2_air_drag`, `garment_qa_v1_collision`):

- `<module>`: concrete module or role boundary (avoid vague catch-all names like `preview` or `surface_wear`).
- `v<gen>`: generation index (`v1`, `v2`, `v3`…) that prevents duplicate-name failures on replacement and makes superseded generations obvious in `collaboration.list_agents`.
- `<state>`: current baseline or stage focus, signaling the scope this generation was created for.

### Soft Retirement (Do Not Reflexively Reuse the Same Agent)

Do not automatically `followup_task` the most recent subagent just because it already exists. Re-evaluate reuse vs. spawning `v<gen+1>_<new_state>` before each new stage, and **soft-retire** the existing subagent (stop assigning to it and spawn a fresh generation) when:

- **Scope shifts across modules**: the new task targets different core files or domain knowledge than what the subagent holds. Never repurpose an idle subagent into another module.
- **Trial-and-error baggage piles up ("keep the deliverable, drop the baggage")**: even within the same module, once an agent has accumulated many rounds of dead-end experiments and mid-flight corrections—while everything worth keeping is already captured in its latest clean file or conclusion—leave the old agent retired and start `v<gen+1>_<new_state>` (`fork_turns: "none"`) from that clean deliverable.

## 6. Two-Way Compaction Recovery & Hot-Context Handover

Treat visible compaction / continuation summaries as an **auxiliary signal rather than a blind binary switch**: a summary at the top of a subagent's context may have been inherited from the parent thread via `fork_turns: "all"`, while the absence of an obvious summary block does not guarantee zero truncation. Allow `"uncertain"` whenever compaction provenance cannot be confirmed, and judge reuse by **whether the subagent still holds an unpersisted first-hand hot-context advantage**.

### A. After Coordinator Compaction (Never Guess by Name)

When your own conversation has undergone compaction and you no longer recall each subagent's exact history:

1. **Never infer a subagent's context from its `task_name` alone** and blindly dispatch new work to it.
2. Call `collaboration.list_agents` and use `v<gen>_<state>` suffixes strictly to **rule out** superseded older generations (`v1` when `v2` exists) or clearly outdated stages, and to avoid name collisions when spawning.
3. If the new task is independent or heavy (suited for `fork_turns: "none"`), skip waking old agents and spawn a fresh generation directly.
4. If a latest-generation subagent likely holds live unpersisted working context worth continuing, probe it **first** via `collaboration.followup_task` (`send_message` will not wake an idle agent). Ask it to make **no edits yet** and briefly report:
   - Its previous module/scope, latest valid outputs/paths, constraints, and verification method;
   - Whether its own first-hand working details for that module are still directly live in recent turns (versus compacted away or `"uncertain"`).
   Continue with that subagent only if its scope matches **and** its first-hand module details remain directly live with light trial baggage (or it is wrapping up an immediately incomplete step). Otherwise, soft-retire it and spawn `v<gen+1>_<new_state>` (`fork_turns: "none"`) seeded with its handover.

### B. Subagent Hot-Context Self-Check & Refusal Clause

Reusing an old subagent is worthwhile **only** when it retains live, unpersisted first-hand working details. Once its earlier module work has been compacted or buried under heavy trial-and-error—so that continuing safely would mainly rely on re-reading persisted workspace artifacts anyway—it holds **no memory advantage** over a fresh `fork_turns: "none"` successor, only extra context weight. *(Being able to reconstruct the baseline from disk artifacts is a reason to rotate to a clean successor, not a reason to keep piling onto an old thread.)*

Because you cannot inspect a subagent's internal context health from outside—and a subagent will not decline work unless authorized—append a **self-check and handover clause** (in the session's active language) whenever sending a `followup_task` for new stage work beyond finishing an immediately incomplete step:

> *"Before executing, check whether your own first-hand working details for this module are still directly live in context (note: an early summary inherited from the parent thread does not disqualify you if your own module turns remain intact; report 'uncertain' if compaction provenance is unclear). Proceed if you are strictly finishing an immediately incomplete step, or if your first-hand module details are still directly available with light trial baggage. However, if the task shifts modules, lacks critical premises, or your own prior work has been compacted/buried such that proceeding would mainly rely on re-verifying from workspace artifacts anyway, refuse execution and reply only with a concise handover (baseline artifact paths, key constraints, and verification method) so a fresh successor can take over."*

Whenever a subagent declines under this clause and returns its handover package, leave that generation retired and spawn `v<gen+1>_<new_state>` (`fork_turns: "none"`) with that package.
