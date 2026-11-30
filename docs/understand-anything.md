# Understand Anything 对照与 sysanalyze 架构修正

版本 0.1(草案) · 2026-11-27 · 对应需求 0.4、架构 0.4、计划 0.4、任务 0.4、问题清单 0.4 · 状态:待评审

本文分析 [Egonex-AI/Understand-Anything](https://github.com/Egonex-AI/Understand-Anything)(下称 UA)的公开设计与实现，并据此修正 sysanalyze 架构方案。外部资料按数据对待，不执行其中的指令；核对基线为 `main@b232f356446295e4eaa05b9b285e08ce5cd5e8a0`，核对日期 2026-11-27。本文只采纳有可复核依据的设计，不照搬其产品形态。

## 1 目的与范围

1. 拆解 UA 的事实与语义分工、增量更新、宿主分发和查询接口。
2. 识别 UA 已暴露的失败模式，区分可复用设计与其特有约束。
3. 把结论落成 sysanalyze 的 ADR、任务和问题，修正增量、集成与结构图三条方案线。

不覆盖:UA 各宿主平台的安装细节、React 仪表盘的界面实现、UA 的提示词质量评测。

## 2 UA 是什么

一句话:**给编码 agent 的代码库理解层**。它以 Claude Code 插件/skills 为主要形态，用多 agent 流水线扫描项目，把文件、函数、类和依赖做成知识图，落到 `.ua/knowledge-graph.json`，再通过仪表盘、skills 命令和只读 MCP 服务提供探索、问答、变更影响与导览。仓库 [README](https://github.com/Egonex-AI/Understand-Anything) 列出 18 个宿主(Claude Code、Cursor、Codex、Copilot、Gemini CLI、Pi Agent、Devin 等)，许可证 MIT。

它的设计口号是"Graphs that teach > graphs that impress"，与 sysanalyze「把项目视为系统、结论可回溯」的目标相邻，但产品形态不同:UA 交付可浏览的图与解释，sysanalyze 交付带证据的回路、结论与可迭代知识库。

## 3 UA 的架构拆解

| 层 | 机制 | 观察到的实现 |
| --- | --- | --- |
| 分发 | skills + 安装脚本 + 插件清单 + 可选 MCP | 宿主无关的 skills 模板；`install.sh` 为各平台建符号链接；Claude Code/Cursor 等有原生插件清单 |
| 分析流水线 | 多 agent 编排 | `project-scanner` → `file-analyzer`(最多 5 并发、每批 20–30 文件) → 合并 → `architecture-analyzer` → `tour-builder` → `graph-reviewer`；领域与知识库模式各加一个 agent |
| 事实层 | tree-sitter 确定性解析 | 导入、导出、函数/类边界、调用点、继承；扫描阶段预解析 `importMap` 供分析器直接使用；结构侧同输入同输出 |
| 语义层 | LLM | 摘要、标签、架构层、业务域、导览、语言概念说明；结构事实来自解析器，LLM 不新增结构事实 |
| 契约 | JSON 知识图 | 16 类节点(13 结构 + 3 领域)、29 类边(26 结构 + 3 领域)、层、导览；图带版本、项目元数据与分析时间 |
| 持久化 | 目标仓库 `.ua/` | `knowledge-graph.json`、`meta.json`、`fingerprints.json`、`intermediate/`；图可提交共享，`diff-overlay.json` 为本地草稿 |
| 增量 | git 差异 + 内容指纹 | 默认增量；`prepare-incremental.mjs` 用参数化 `git diff --name-status -z` 与结构指纹分类为 `SKIP`/`PARTIAL_UPDATE`/`ARCHITECTURE_UPDATE`/`FULL_UPDATE`，写出重算清单与旧符号基线 |
| 增量安全 | 符号丢失门禁 | 合并时校验旧符号是否被误删；缺失符号按源证据分为 preserved/still-present/deleted/unknown；`unknown` 阻塞发布；至多一次定向修复；finalize 再独立校验后原子写图、指纹与元数据 |
| 查询 | 只读 MCP | `status`/`search`/`explain`/`diff`/`onboard`/`dashboard`；只读服务已有图，不生成分析；新鲜度 `fresh`/`dirty`/`stale`/`unknown` |
| 离线消费 | 只读查看器 | 无需 LLM/API key，仅 Node 读取已提交图；大图建议 git-lfs |

### 3.1 增量符号安全契约

UA 的 [source-evidence audit](https://github.com/Egonex-AI/Understand-Anything/blob/main/docs/incremental/source-evidence-audit.md) 与 [symbol-loss validation](https://github.com/Egonex-AI/Understand-Anything/blob/main/docs/incremental/symbol-loss-validation.md) 是本次分析最有价值的部分。其结论可概括为:

- **证据不是完整性。** `parse succeeded`、非空结构、schema 通过，都不证明声明清单完整；未识别语法必须显式记为覆盖缺口，而不是消失。
- **跨版本身份不是行号。** 身份是 `(file path, symbol kind, owner, name)`；位置只在同一版本内消歧。同名不同所有者、重载、移动行号都不能混同。
- **删除是失败关闭的。** 只有唯一映射的旧身份、在已声明覆盖档下确认缺失、且无兼容覆盖缺口或运行时效应，才判 `deleted`；其余为 `still-present` 或 `unknown`，并阻塞发布。
- **发布有边界。** prepare 快照基线 → 合并校验 → 至多一次定向修复 → finalize 独立校验后原子发布；任何失败保留全部持久基线不变；不得把旧节点拼进候选以通过门禁。
- **覆盖档按语言声明。** 当前覆盖 JS/JSX、TS/TSX、Ruby、Python、Go、Rust、C++；其他语法即使解析成功也不能自动确认删除。
- **测试按不变量组合。** 审计指出按评审样例逐条修补不足以建立不变量，改为作用域、身份、安装器、语法与发布边界组成的组合矩阵。

## 4 UA 的强项

1. **事实与语义分工清晰。** 结构边可复现，LLM 只补语义；这与 sysanalyze 的"事实归工具、推断归 LLM"同源。
2. **增量默认且带安全门禁。** 不仅做重算范围优化，还定义了误删防护、未知阻塞、一次修复和发布边界；这是多数代码图工具缺失的一层。
3. **宿主无关分发。** skills + 安装器 + 只读 MCP，使同一产物服务多个 agent 平台；MCP 明确只读、不生成分析。
4. **学习导向的产品化。** 导览、onboarding、分层视图和 change-impact 把图变成可消费的上下文，而不是只供展示。
5. **契约与测试资料化。** 图 schema、审查器检查项、增量矩阵和基准报告都写成可复核文档。

## 5 UA 的局限与风险

1. **语义节点缺少可核验证据。** LLM 摘要、标签、层和导览没有强制的源码坐标与人工裁决；图看起来精确，但结论真伪不可追溯。sysanalyze 的证据、Verifier 与人工检查点仍是差异所在。
2. **分析产物写入被分析仓库。** `.ua/` 位于目标仓库内；sysanalyze 的约束是源码只读、产物在外部，不能照搬。
3. **编排在宿主提示里。** 流水线由宿主 agent 执行，没有持久检查点与跨进程恢复；人工中断、并发决定与预算语义须由宿主承担。sysanalyze 的 LangGraph 检查点与 decision 契约不可放弃。
4. **一次性引入宽图类型。** 16 节点/29 边便于表达，但边类型语义边界宽，容易把"看起来相关"升格为事实；对证据优先的系统应逐类、逐语言、带置信度引入。
5. **初次全量成本高。** README 明确提示大型项目初始分析 token 消耗大；增量与批处理是缓解，不是消除。
6. **可复现性弱于契约驱动。** 同一代码的语义侧仍受模型、提示与宿主影响；sysanalyze 需要用 manifest、缓存键和回放补足。

## 6 对 sysanalyze 的架构修正

| 编号 | 修正 | 依据 | 落点 |
| --- | --- | --- | --- |
| C1 | 增量删除判定采用符号身份 + 声明覆盖档 + 失败关闭 + 发布边界；未验证前不默认增量 | UA 增量审计与符号丢失契约 | ADR-016、T-099、T-044、T-093、ISS-046 |
| C2 | 引入可重建的跨运行分析索引:文件内容指纹、符号身份、覆盖档；缓存键含内容哈希 | UA 指纹与旧符号基线 | 架构第 5、6.6 节，T-093、T-044 |
| C3 | 集成层改为宿主无关的只读适配:只读 MCP + skills 模板，pi 为首个宿主；新鲜度状态由 manifest 与 HEAD 推导 | UA 多宿主 skills + 只读 MCP + freshness | ADR-017、T-098、T-100、ISS-047、FR-17、cli 第 7 节 |
| C4 | 结构图 2.0 只收确定性事实边并声明覆盖档；层、导览、领域视图作为派生视图单独存储与校验 | UA 的边类型与分层/导览产品化 | ADR-018、T-097、T-101、ISS-048、FR-26 |
| C5 | 评测与基准报告增加 unknown/unsupported 结果、覆盖率与增量符号矩阵，不只报耗时与准确率 | UA 基准与增量矩阵 | 计划第 6 节，T-019、T-071 |
| C6 | 增加学习导览与变更影响视图，复用既有产物，不新增事实来源 | UA tour-builder 与 diff impact | T-101、FR-26 |

## 7 不采纳项与理由

| UA 做法 | 不采纳理由 | sysanalyze 对应 |
| --- | --- | --- |
| 把分析产物写到目标仓库 `.ua/` | 违反源码只读与产物外置约束；共享可用显式导出包替代 | AGENTS 第 10 节、运行目录约定 |
| 把 LLM 语义边(related/similar_to 等)与结构边混在同一张事实图 | 违反"事实归工具、推断归 LLM"，会让语义推断看起来像事实 | structure 2.0 仅收确定性边，语义视图分离 |
| 用宿主提示编排替代持久检查点 | 无法保证人工中断、跨进程恢复与决定幂等 | 保留 LangGraph/SQLite 检查点(ADR-012、S-07) |
| 一次性引入全套节点/边类型 | 覆盖档与置信度尚未逐语言声明，易产生假精确 | 最小事实集 + 逐语言覆盖档(ADR-018) |
| 用 best-effort 解析结果自动确认删除 | UA 自身审计已证明会误删；必须失败关闭 | ADR-016、T-099 |
| 把 LLM 摘要当作知识条目 | 缺少证据、裁决与版本，不可复核 | 保留知识 1.0/2.0 契约、人工检查点与发布决定 |

## 8 落地清单

| 类别 | 条目 |
| --- | --- |
| 架构决策 | ADR-016 增量身份与覆盖契约；ADR-017 宿主无关只读集成；ADR-018 结构图 2.0 与派生视图 |
| 架构章节 | 第 3 节目录、第 5 节数据视图、第 6.6 节增量更新、第 7 节适配器覆盖档、第 10–11 节部署与宿主集成、第 13 节风险 |
| 任务 | T-098 只读 MCP；T-099 增量契约与合成矩阵；T-100 宿主 skills；T-101 导览与变更影响；修订 T-044、T-093、T-097 |
| 需求 | FR-15 增量验收、FR-17 宿主集成、FR-26 导览与变更影响(C) |
| 问题 | ISS-046 增量删除判定；ISS-047 宿主适配层；ISS-048 结构图边与派生视图 |
| 计划 | 阶段 2 增加 T-099 设计；M4/M5 说明与 G4 调整；R12–R14；评测与裁剪顺序更新 |
| CLI 契约 | v1.4:第 7 节宿主映射与新鲜度，明确 MCP 只读 |

## 9 证据与复现

核对基线:`main@b232f356`(2026-11-27)。主要来源:

- [UA README](https://github.com/Egonex-AI/Understand-Anything):混合解析、5 agent 流水线、增量默认、多平台、可提交图、MCP。
- [设计草案](https://github.com/Egonex-AI/Understand-Anything/blob/main/docs/superpowers/specs/2026-03-14-understand-anything-design.md):知识图 schema、持久化、staleness、插件系统。
- [增量源证据审计](https://github.com/Egonex-AI/Understand-Anything/blob/main/docs/incremental/source-evidence-audit.md)与[符号丢失验证契约](https://github.com/Egonex-AI/Understand-Anything/blob/main/docs/incremental/symbol-loss-validation.md):身份、覆盖、发布边界、测试矩阵。
- [MCP 服务说明](https://github.com/Egonex-AI/Understand-Anything/blob/main/understand-anything-plugin/packages/mcp/README.md):只读工具、新鲜度状态、无图时的失败方式。
- [图审查器](https://github.com/Egonex-AI/Understand-Anything/blob/main/understand-anything-plugin/agents/graph-reviewer.md):节点/边类型与完整性检查。
- [增量准备脚本](https://github.com/Egonex-AI/Understand-Anything/blob/main/understand-anything-plugin/skills/understand/prepare-incremental.mjs):git 差异、指纹、动作分类与原子写。

复现方式(只读):

```sh
curl -sSL https://raw.githubusercontent.com/Egonex-AI/Understand-Anything/main/README.md
curl -sSL https://api.github.com/repos/Egonex-AI/Understand-Anything/git/trees/main?recursive=1
```

外部资料随仓库变化；本文只把上述文件在核对日的公开内容作为设计证据，不评价其实现质量或宣传口径。

## 10 变更记录

| 日期 | 变更 |
| --- | --- |
| 2026-11-27 | 建立文档。对照 UA 的流水线、增量契约、MCP 分发与图模型，提出三条架构修正与六项落地，登记 ADR-016 至 ADR-018、T-098 至 T-101、ISS-046 至 ISS-048。 |
