# Brood

[English](./README.md) | 简体中文

面向 **OpenAI Codex**（`collaboration.spawn_agent`、`followup_task`、`send_message`、`list_agents`）的上下文高效型子代理调度 Skill。

Brood 重点解决长周期多子代理协作中的三类高频问题：无脑克隆父线程上下文导致的膨胀、将强耦合任务平摊拆分引发的跨代理通信税，以及因缺乏退休工具与经历 Compact 而导致的旧代理过度续派或看名错派。

---

## 安装方式

### 方式一：在 Codex 对话内安装（`$skill-installer`）

直接在 Codex 中输入：

```text
$skill-installer install https://github.com/DevriesL/brood/tree/main/skills/brood
```

或直接运行 Codex 内置安装脚本：

```bash
python3 ~/.codex/skills/.system/skill-installer/scripts/install-skill-from-github.py \
  --repo DevriesL/brood \
  --path skills/brood
```

### 方式二：使用通用 Agent Skills CLI（`npx skills`）

```bash
npx skills add DevriesL/brood -g -a codex
```

### 方式三：直接克隆到 `$CODEX_HOME/skills`

Codex 启动时会自动递归扫描 `~/.codex/skills` 下的 `SKILL.md`：

```bash
git clone https://github.com/DevriesL/brood.git ~/.codex/skills/brood
```

安装完成后重启 Codex 即可识别并启用 `$brood`。

---

## 核心原则

1. **主代理保持薄协调层（Thin Coordinator）**
   将重度代码调研、构建测试、反复调参与验证下放给子代理；主线程专注阅读结果与调度裁决，从而降低主代理自身触发 Compact 的频率，并在确需 fork 时保持父上下文干净。
2. **排他模块边界与读写分离（Bounded Ownership & Author/Verifier Split）**
   按“掌握有限模块上下文即可闭环整串相关任务”的原则打包派活，拒绝把强耦合任务平摊给多个并行代理。严格区分独占修改权的**执行者（Author）**与只测只查绝不改文件的**验收者（Verifier）**。
3. **按目的选择 `fork_turns`**
   紧接着主代理手头热上下文顺延的任务用 `"all"`；独立支线、探索主代理自身不掌握的知识/陌生模块，或预期工作量很大的重活一律用 `"none"`，为子代理留出充裕干净的独立上下文空间。
4. **以产物路径交接，不当复读机**
   跨代理交接只传递落盘文件路径与精简接口结论，不在消息里大段复制粘贴长报告。注意 `send_message` 无法唤醒空闲代理，启动新一轮任务必须使用 `followup_task`。
5. **`<module>_v<gen>_<state>` 命名与软退休**
   使用如 `skirt_wear_v1_panel_fit` -> `skirt_wear_v2_air_drag` 的“模块 + 代际号 + 当前基线/焦点”命名，既防重名报错，又为代理标记阶段边界；跨模块或试错包袱过重时果断“留产物、去包袱”，软退休旧代并起新一代代理。
6. **双向防 Compact 失忆与交接换代**
   主代理 Compact 后严禁仅凭名字盲派：先通过 `list_agents` 的代际与现状后缀排除过时旧代，再通过 `followup_task` 对拟复用代理摸底确认；当子代理无法保有完整一手热上下文时，回传精简交接包并换由全新的 `v<gen+1>` 接手。

---

## 目录结构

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

## 开源协议

[MIT](./LICENSE)
