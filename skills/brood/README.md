# Brood

English | [简体中文](./README.zh-CN.md)

Context-efficient subagent orchestration skill for **OpenAI Codex** (`collaboration.spawn_agent`, `followup_task`, `send_message`, `list_agents`).

Brood addresses three recurring failure modes in long-running multi-agent Codex sessions: redundant parent-context cloning, cross-agent sync chatter caused by slicing coupled tasks evenly, and stale agent over-reuse or misrouting after context compaction.

---

## Installation

### Option 1: Inside Codex (`$skill-installer`)

Ask Codex directly:

```text
$skill-installer install https://github.com/DevriesL/brood/tree/main/skills/brood
```

Or invoke the bundled installer script:

```bash
python3 ~/.codex/skills/.system/skill-installer/scripts/install-skill-from-github.py \
  --repo DevriesL/brood \
  --path skills/brood
```

### Option 2: Agent Skills CLI (`npx skills`)

```bash
npx skills add DevriesL/brood -g -a codex
```

### Option 3: Git Clone (`$CODEX_HOME/skills`)

Codex scans `~/.codex/skills` recursively for `SKILL.md`:

```bash
git clone https://github.com/DevriesL/brood.git ~/.codex/skills/brood
```

Restart Codex after installation so `$brood` is loaded.

---

## Core Principles

1. **Stay a Thin Coordinator**
   Delegate heavy exploration, builds/tests, iterative tuning, and verification runs to subagents. Keep the coordinator thread lean so it compacts less often and stays clean when forking is needed.
2. **Bounded Ownership & Read/Write Separation**
   Pack coupled work on the same module onto a single subagent rather than slicing labor evenly across parallel workers. Separate write-owning **Authors** from read/test-only **Verifiers** so verifiers never edit an author's files.
3. **Purpose-Driven `fork_turns`**
   Use `"all"` when directly extending active work warm in your immediate turns; use `"none"` for orthogonal side tasks, unfamiliar domain discovery (where the parent lacks the context anyway), or heavy multi-step workloads needing maximum clean context runway.
4. **Artifact-Path Handoffs**
   Pass workspace file paths and concise interface facts across subagents rather than copy-pasting long reports. Use `followup_task` (not `send_message`) whenever waking an idle subagent.
5. **`<module>_v<gen>_<state>` Naming & Soft Retirement**
   Name agents like `skirt_wear_v1_panel_fit` -> `skirt_wear_v2_air_drag` to prevent duplicate-name collisions, mark stage baselines, and soft-retire agents when shifting modules or shedding heavy trial-and-error baggage.
6. **Two-Way Compaction Recovery & Subagent Handover**
   After coordinator compaction, never guess duties from `task_name` alone: filter out superseded `v<gen>` agents via `list_agents` and probe candidate latest-generation agents via `followup_task` before dispatching new stage work. Require subagents lacking intact working context after compaction to hand over concise baselines and paths for a fresh `v<gen+1>` successor.

---

## Repository Layout

```text
brood/
├── skills/
│   └── brood/
│       ├── SKILL.md
│       └── agents/
│           └── openai.yaml
├── LICENSE
├── README.md
└── README.zh-CN.md
```

## License

[MIT](./LICENSE)
