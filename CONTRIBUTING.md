# Contributing to AgentRig

感谢你帮助 AgentRig 变得更可靠。AgentRig 的核心承诺是：评测事实可复现、副作用围栏可验证、失败不会被漂亮的输出掩盖。代码、测试和文档改动都应维护这些承诺。

提交前请先阅读[行为准则](./CODE_OF_CONDUCT.md)。使用问题见[支持指南](./SUPPORT.md)；安全漏洞必须按[安全策略](./SECURITY.md)私密报告。

## 开始之前

- 搜索现有 Issue，避免重复工作；
- Bug 请提供最小复现、环境信息和脱敏日志；
- 较大的功能或架构改动先创建 Issue，说明动机、边界和兼容性；
- 不要在 Issue、PR、Fixture、截图或日志中提交 Token、API Key、业务数据和本机绝对路径。

## 开发环境

仅需 Python 3.12+ 与 [uv](https://docs.astral.sh/uv/)（零数据库、零 Node.js 构建链）：

```bash
git clone https://github.com/ChenCJ-io/agentrig.git
cd agentrig
uv sync --extra dev --group frameworks
```

验证安装（零 API Key 冒烟）：

```bash
uv run agentrig inspect examples/refund_agent/agent.py:agent --json
uv run agentrig test --config examples/refund_agent/agentrig.yaml --report /tmp/agentrig-smoke.html
```

## 分支与改动范围

1. 从最新 `main` 创建短生命周期分支，例如 `feat/tag-filter` 或 `fix/diff-gates`；
2. 让每个提交只表达一个可审阅意图；
3. 行为变化必须有测试，接口或工作流变化必须同步更新文档与内置 `SKILL.md`；
4. 不要混入 `.agentrig/runs/` 产物、本地缓存、Secret 或无关格式化；
5. 提交信息使用约定式前缀：`feat:`、`fix:`、`docs:`、`refactor:`、`test:`、`chore:`。

## 架构不变量

改动不应破坏以下边界（详见 [docs/architecture.md](./docs/architecture.md)）：

- **`completed != pass`**：退出码严格区分 `0`（通过）、`2`（行为失败 / 回归 / 门禁不通过）、`3`（执行异常 / 无法判定）；
- **SDK 零第三方顶层依赖**：`src/agentrig/sdk/` 在被测虚拟环境中运行，必须仅依赖标准库且保持 Python 3.10 语法兼容（由 `tests/sdk/test_sdk_boundary.py` 的 AST 单测强制校验）；
- **可逆框架 Hook**：所有框架适配器必须实现 `close()` 完整还原原始 Hook/Wrapper，保证进程内多次 `with agentrig.replay(...)` 不叠加泄漏；
- **诚实归因与同口径对比**：缺失 Token 字段绝不静默当 0；未配价子模型必须通过 `unpriced_models` 与 `cost_complete: false` 显式透出；A/B Diff 效率指标必须按重叠 `case_id` 交集计算；
- **无明文密钥**：`agentrig.yaml` 的 `env:` 拒绝明文密钥，凭据仅通过 `inherit_env` / `api_key_env` 引用环境变量。

## 验证矩阵

提交 PR 前请运行完整本地校验（与 `.github/workflows/ci.yml` 保持一致）：

```bash
bash scripts/check_repo_hygiene.sh
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy
uv run pytest -q
```

## 目录速览

```text
src/agentrig/
├── __init__.py        # Python / pytest 公共入口：replay()、record()、tool()、observe()、current()
├── schema.py          # Pydantic v2 数据契约（配置、用例、录像、运行报告、Diff、门禁）
├── config.py          # YAML 加载、标签/正则筛选、--rerun-failed 与历史运行定位
├── pricing.py         # 严格与部分多模型计价 + 通配符费率
├── sdk/               # 标准库子进程 Harness 与 6 个框架适配器（LangGraph/Agno/OpenAI Agents/PydanticAI/AgentScope/callable）
├── tools/             # 3 模式工具控制器（replay / simulate / live）、副作用围栏、参数匹配与校验
├── session.py         # 进程内 pytest RigSession
├── runner.py          # 并发执行、warmup、瞬态重试、repeat 稳定性统计与 ATIF v1.2 导出
├── evaluate/          # 确定性规则评估、可选 LLM Rubric Judge、同口径 Diff 与 CI 门禁
├── report/            # 失败根因摘录、终端、GitHub Markdown、JUnit XML 与单文件离线 HTML 报告
├── cli.py             # 7 条 CLI 命令
└── skills/agentrig/   # 内置 Coding Agent SKILL.md
```

## 文档和生成材料

- Markdown 以短段落、可执行命令和明确状态为主，避免把未实现设想写成已有能力；
- 中文 `README.zh-CN.md` 与英文 `README.md` 的能力、命令和示例保持同步；
- 提交前务必通过 `scripts/check_repo_hygiene.sh`，防止泄露本机路径或私有名称。

## 发布

维护者按以下步骤发布新版本：

1. 在 PR 中更新 `pyproject.toml` 与 `src/agentrig/__init__.py` 的版本号，并将 `CHANGELOG.md` 的 `Unreleased` 整理为版本段落；
2. 合并到 `main` 后打 `v<版本号>` 标签并推送；
3. `.github/workflows/release.yml` 自动构建 wheel/sdist；若配置了 PyPI trusted publisher 且仓库变量 `PYPI_PUBLISH=true`，将自动发布至 PyPI。
