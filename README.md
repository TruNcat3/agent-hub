# AgentHub

多平台 agent 编排中枢：把 Hermes / OpenCode / Codex / Claude Code 四个 agent CLI 统一到「模块 × agent × 模型 × 工作流」的管理界面，GUI 与 TUI 共用同一套配置、权限和工作流引擎。

## 目录结构

```
agent-hub/
├── agenthub/
│   ├── config.py            # 读取 agents.yaml / permissions.yaml / workflows/*.yaml
│   ├── adapters/__init__.py # 每个 agent 的命令模板与执行（含离线 MockAdapter）
│   ├── workflow/engine.py   # 依赖调度、并行组、权限审批、状态事件、追问
│   ├── ui/gui.py            # tkinter 桌面界面
│   ├── ui/tui.py            # Textual 终端界面
│   └── __main__.py          # CLI 入口：agents / workflows / run / tui / gui
├── config/
│   ├── agents.yaml          # 各 agent 的 binary、命令模板、可选模型列表
│   ├── permissions.yaml     # 权限档：read-only / workspace-write / full-trust
│   └── workflows/default.yaml  # 默认六段工作流
├── demo_workflow.py         # 离线演示（mock 适配器，不调用真实 agent）
└── tests/test_hub.py        # 7 项测试
```

## 运行

```bash
cd agent-hub
python -m agenthub agents
python -m agenthub workflows
python -m agenthub run --workflow default-pipeline --input "..."          # 真实 agent 调用
python -m agenthub run --workflow default-pipeline --input "..." --mock   # 离线
python -m agenthub tui --workflow default-pipeline
python -m agenthub gui --workflow default-pipeline
python demo_workflow.py --input "..." --workdir demo-workspace
python -m pytest -q
```

## 设计要点

- **模块联动**：工作流每段声明 `module`、`agent`、`model`，引擎把前段输出作为 `{{context}}` 注入下一段提示词，形成 intake → design → implement → review → verify → report。
- **模型自由选择**：`agents.yaml` 中每个 agent 有自己的 `models` 列表；GUI/TUI 下拉框动态切换，`run()` 支持 `model_overrides` 按阶段覆盖。
- **状态展示**：引擎发出 `queued/running/done/failed/skipped` 事件，GUI 刷新表格并写日志，TUI 用 DataTable + RichLog 实时显示。
- **权限**：`permissions.yaml` 定义允许工具集、是否可写工作区、审批模式；read-only 阶段即使有 `output` 字段也不会写文件。
- **工作流可扩展**：新增 `config/workflows/<name>.yaml` 即可，无需改代码。
- **追问**：GUI 的 Ask 与 TUI 的 Ask 把当前阶段上下文加问题发给同一 agent。

## 安装与限制

- GUI 只需 `tkinter`（多数 CPython 自带）；TUI 需 `pip install textual`。
- 真实调用要求 `hermes` / `opencode` / `codex` / `claude` 在 PATH 上；未安装时适配器返回 127 并提示，不会伪造结果。
- 命令模板在 `config/agents.yaml` 中，可按实际 CLI 版本调整。
