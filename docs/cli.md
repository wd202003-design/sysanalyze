# sysanalyze CLI 与协议契约 (v1.5 草案 · 2026-12-01)

适配层(CLI / pi 扩展 / CI)只依赖本文件与 `schemas/`,不得依赖内核内部代码。

## 1. 约定

- 所有命令默认输出**单个 JSON 对象**到 stdout;`--format jsonl` 用于事件流;显式指定 `show RUN_ID cld --format md` 时输出原始 Mermaid 文本。日志写 stderr。
- 按字段解析规范化相对路径。`span.path`、`source.path` 相对被分析仓库根，manifest 与事件的产物引用相对运行目录，知识库 `snippet_path` 相对知识库所在的工作区根。读取时先规范化并核对允许的根目录（ISS-011）。
- 每个产物带 `schema_version`(`主.次`)。次版本只增可选字段;破坏性修改升主版本。
  生产者写入自己的版本,消费者按主版本校验,遇未知字段按 schema 严格拒绝并提示升级。
- 任何结论、回路、知识库条目必须带 `evidence`,无证据降级为 `speculative` 或不输出。
- 自 v1.3 起,命令与阶段表增加「当前状态」列;状态变化须同步本页,不得以未实现能力作为适配层依赖。
- 自 v1.4 起,宿主适配层只读 CLI 输出;只读 MCP 服务不生成分析、不写运行目录(ADR-017)。

## 2. 命令

### 当前可运行的命令

在仓库根执行 `uv sync --locked` 后，可以用以下命令校验领域监督样本，或对已有提交的本地 Git 工作树做只读清点。示例路径 `/path/to/repository` 替换为分析目标，运行目录必须位于目标之外。

```sh
uv run sysanalyze schema validate examples/loops.example.json
uv run sysanalyze dataset validate examples/domain_sample.example.json
uv run sysanalyze run --repo /path/to/repository --goal learn --stage scan_boundary --runs-dir ./runs
uv run sysanalyze status RUN_ID --runs-dir ./runs
uv run sysanalyze events RUN_ID --runs-dir ./runs --since-seq 1
```

运行以 HEAD 或 `--commit` 指定的完整小写 SHA-1 为准。所有阶段仅读取本地 Git 对象，跳过未提交改动、符号链接和子模块。显式选择静态阶段时，结束后一次性发布清单、事件与产物。完整编排按阶段发布。事件游标 `--since-seq` 返回序号严格大于游标的 JSONL 事件。缺失运行或产物返回 50。

| 阶段 | 输出与边界 |
| --- | --- |
| `scan_boundary` | 清点常规文件、Go/Python/Java/TypeScript 源文件和 Markdown、RST、TXT、README 文档 |
| `build_graph` | 生成 `graph/structure.json`。Python、TypeScript/TSX 符号和 Markdown ATX 章节带证据行区间。动态或无法解析的位置见 warnings。Go、Java、RST、TXT 与无扩展 README 当前只定位文件 |
| `model_systems` | 运行本地确定性候选规则并生成 `loops.json`。Python 覆盖有限的重试退避、令牌桶和缓存写回模式；TypeScript 覆盖循环中有数量上限的集合准入模式。输出为低置信度候选，运行时闭环由后续验证阶段核实 |

```sh
uv run --locked sysanalyze run --repo /path/to/repository --goal learn --stage build_graph --commit FULL_SHA --runs-dir ./runs
uv run --locked sysanalyze show GRAPH_RUN_ID structure --runs-dir ./runs
uv run --locked sysanalyze show GRAPH_RUN_ID evidence --symbol execute --title builder --runs-dir ./runs
uv run --locked sysanalyze show GRAPH_RUN_ID evidence --repo /path/to/repository --path docs --text builder --limit 10 --runs-dir ./runs
uv run --locked sysanalyze run --repo /path/to/repository --goal learn --stage model_systems --commit FULL_SHA --runs-dir ./runs
uv run --locked sysanalyze show RULE_RUN_ID loops --runs-dir ./runs
```

将占位符替换为相应提交或相应阶段返回的运行 ID。`show evidence` 根据路径、符号、测试回调名或章节名返回提交及证据行区间。符号与标题同时提供时返回两类匹配。加 `--text` 时必须提供 `--repo` 和 `--path`，结果为该提交中逐行区分大小写的字面命中。文本查询仅返回坐标。`--limit` 控制展示条数，`total` 为截断前总数。建图与规则跳过超过 2 MiB 的单个 blob 并记录缺口，选中文件累计超过 128 MiB 时以 `E_BUDGET_EXCEEDED` 结束。产物的 SHA-256 在发布前及 `show` 读取时核对。

**清点覆盖与版本迁移。** 对有受支持源码的提交，若命中未支持的疑似源码扩展名，`status` 的 `repo.coverage_gaps` 按小写扩展名给出文件数（例如 `{".cs":1,".js":1}`），`scan_boundary` 的阶段摘要及一条 `W_UNCOVERED_SOURCE` 告警报告同一缺口。这是扩展名清单，不代表识别了所有语言，更不是知识召回率。完全没有受支持源码时仍返回 `E_REPO_UNSUPPORTED`（30）。

manifest 的语言主版本不变：含 TS/TSX 用 2.x，其余用 1.x。仅有缺口时才写新字段并用 1.1 / 2.1；旧严格消费者须升级，不能把历史清单缺少该字段解释为已验证全面覆盖。无缺口仍写 1.0 / 2.0。loops 继续使用 1.0 / 2.0；事件、`structure` 与 `evidence_gold` 均不因本次变更升版。[结构图契约](structure.md) · [人工基线与评测](pilot.md)

**校验边界。** `schema validate FILE --schema knowledge` 可校验任意文件名的知识提案。`--schema` 是内置契约名，不是外部 schema 路径；省略时沿用约定文件名，未知文件名再尝试从内容确定唯一契约。契约校验包括已登记的语义规则，不读取仓库。要核对知识提案的引用，用 `schema validate FILE --schema knowledge --repo REPO`：按提案的固定提交校验每条支持与反证的路径和行区间，不使用未提交的工作树。`evidence_checked:true` 只表示坐标核对通过，不表示陈述成立、符号身份已确认或允许复用；未指定仓库或核对失败时为 `false`。其他契约不支持 `--repo`，不得静默略过。`kb scope` 的坐标错误定位到条目、引用和路径。

**领域样本。** `dataset validate FILE...` 接受任意文件名，每文件一份 JSON 样本，校验整个传入集合；同一任务和源码区间重复，或同一仓库出现在多个划分中即失败。该命令仍输出 `{ok, errors}`，成功退出 0、输入无效退出 30。该契约独立使用 1.0；规范化的仓库根相对路径（路径段禁止为空或为单个点）、证据行区间、完整提交号、人工裁决引用和用途授权引用都必须提供。实际训练前还须核验这两项引用、源码与授权范围，虚构示例仅演示格式。

### M2 回路确认与反馈图

完整运行使用 `run --repo REPO --goal learn --model-config CONFIG`，可加 `--commit`、`--max-verify-rounds N`（1 至 10，默认 2）及 `--detach`。配置选择各模型端点及外发范围，或指定离线回放。未提供配置且发现需模型处理的候选时返回 `E_TOOL_MISSING`。没有候选时，运行结束并将绘图阶段记为 skipped。[可复现演练与模型配置](m2.md)

| 操作 | 行为 |
| --- | --- |
| `run --stage model_systems --model-config CONFIG` | 单独运行静态候选与 Modeler，`show RUN_ID modeled` 可读模型结果 |
| `run --stage verify_loops --from-run MODEL_RUN_ID --model-config CONFIG` | 从已校验候选和建模产物启动独立验证运行，固定来源提交。两个命令均须指定相同仓库和运行根 |
| `show RUN_ID scope --repo REPO [--model-config CONFIG]` | 列出拟发送的源码和文档区间、提交及证据包摘要，供逐端点授权 |
| `events RUN_ID --follow [--since-seq N]` | 每行及时刷新；流在本次暂停、终止或待重试错误后结束。重连时传入最后已读 seq |
| `show RUN_ID candidates\|modeled\|verified\|verification` | 分别读取静态候选、建模输出、人工裁决前的验证报告、独立模型意见及反例 |
| `resume RUN_ID --decision FILE` | 以新进程从持久检查点继续。文件须覆盖本次全部待审 ID，每个 ID 恰好一次。重交相同决定可重试 |
| `resume RUN_ID --repo REPO --model-config CONFIG` | 恢复被终止的分析进程。模型阶段需要原配置和相同轮数限制。渲染阶段可直接续跑 |
| `show RUN_ID decision` | 读取已登记且摘要匹配的人工决定 |
| `show RUN_ID cld` | 默认 JSON 对象包含 `mermaid` 与 `svg`。显式 `--format md` 时 stdout 为原始 Mermaid 文本 |

省略 `--stage` 时，验证结束后有待审回路则暂停，返回 10 及 `pending_interrupt`。accept 或 edit 的有效回路进入反馈图，reject 和 defer 保留可追溯的决定。speculative 回路保留在审查资料中。edit 支持 name、description、confidence，以及按 link ID 给出的 polarities。改极性时重算 R/B，清除原有验证结论并标为低置信度候选。图文件、决定及各阶段版本在 manifest 登记路径与 SHA-256。缺少 Graphviz 时渲染返回 40，安装 dot 后可续跑。

`model_config`、`verification` 与 `loop_gold` 为独立的 1.0 契约，分别保存获准部署与预算、逐轮比较记录、独立标注案例。新运行使用既有 manifest 的 artifacts 映射登记产物，旧的静态快照仍可读取。配置样例、四系列冻结响应和标注样例在 `examples/`。

### M3 结论与知识库

完整运行生成 `show RUN_ID findings` 和 `show RUN_ID keycode`。传入 `--knowledge PROPOSAL --model-config CONFIG` 后继续到知识复核，或用 `--stage store_to_kb` 单独启动。通过 `kb scope --repo REPO --knowledge PROPOSAL` 预览准确外发区间。PROPOSAL 使用 knowledge 1.0；`show RUN_ID knowledge_review` 返回主符号切片、依赖、两次独立调用的意见及反例。int-002 决定保存后以 `show RUN_ID reuse_decision` 读取。完整运行在 int-001 后若还要分析知识，resume 须提供原仓库与模型配置。包含 edit 的 int-002 也需要这两个参数。

`kb search|get|check|rebuild` 接受 `--kb-dir DIR`（默认 kb）。search 支持 `--kind specification|architecture|algorithm|business` 以及下表中的代码过滤器。search、get、check 均可指定 `--repository NAME` 和 `--version RUN_ID`；默认查询当前版本。check 需要 `--repo REPO`。search 返回 results 及按仓库映射到版本的 heads，get 返回来源、决定和可选 code_entry，check 返回来源差异和未解析依赖。rebuild 从 knowledge_release 1.0 文件重建索引。[团队发布与两提交验收](m3.md)

### 完整目标协议

下表包含完整协议与当前实现状态;未实现项不得作为适配层依赖。已交付命令与参数以上述章节为准。

| 命令 | 作用 | stdout | 当前状态 |
|---|---|---|---|
| `sysanalyze run --repo PATH --goal learn\|audit\|refactor [--lang L,...] [--runs-dir DIR] [--max-verify-rounds N] [--detach]` | 创建并启动一次分析 | `{run_id, status}`;非 `--detach` 时阻塞到结束或暂停 | 已交付;`--lang` 未实现 |
| `sysanalyze status RUN_ID` | 读取 `manifest.json` | manifest 对象 | 已交付 |
| `sysanalyze events RUN_ID [--since-seq N] [--follow]` | 事件流 | JSONL,每行符合 `events.schema.json` | 已交付 |
| `sysanalyze resume RUN_ID --decision FILE` | 提交人工检查点决定并继续 | `{run_id, status}`;FILE 符合 `decision.schema.json` | 已交付 |
| `sysanalyze cancel RUN_ID` | 取消 | `{run_id, status:"cancelled"}` | 未实现 |
| `sysanalyze show RUN_ID loops\|cld\|findings\|keycode [--id ID]` | 读取产物 | 默认 JSON；`cld --format md` 输出原始 Mermaid | 已交付 |
| `sysanalyze kb search [--code-kind framework\|algorithm\|business] [--role R] [--pattern P] [--lang L] [--topic T] [--reuse copy\|adapt\|reference] [--license-ok SPDX,...] [--text Q] [--limit N]` | 检索知识库 | `{results:[kb_entry 摘要...]}` | 已交付;`--text` 为线性扫描(ISS-044) |
| `sysanalyze kb get ID [--with-snippet]` | 读取条目 | kb_entry(+ 代码) | 已交付 |
| `sysanalyze kb check ID --repo REPO` | 检查来源 commit 是否变化、许可证与依赖 | `{id, status, license_ok, source_changed, issues[]}` | 已交付 |
| `sysanalyze schema validate FILE [--schema NAME] [--repo REPO]` | 校验文件；可选核对知识提案的证据坐标 | `{ok, errors[], evidence_checked}` | 已交付 |

`run --lang` 选项尚未实现。v1 语言口径见 ADR-011:Python 与 TypeScript/TSX 为符号级;Go、Java 为文件级,符号级结构图由 T-092 补齐。

**知识库代码条目 2.0（T-080、ISS-010）。** 写入与读取都要求当前版本、主符号类别和至少一条可定位的代码证据。支持 TypeScript/TSX。迁移 1.x 条目时须重新核对来源、补齐类别和证据，再提交复用确认。未经迁移的条目不能通过当前校验。系统角色、使用的框架名称与代码类别分别记录。

## 3. 退出码

| 码 | 含义 |
|---|---|
| 0 | 成功 / 运行完成 |
| 2 | 参数错误 |
| 10 | **已暂停,等待人工决定**(stdout 含 `pending_interrupt`),不是失败 |
| 20 | 阶段失败(详见 `error` 事件) |
| 30 | 输入或产物未通过 schema 校验 |
| 40 | 外部工具缺失或不可用 |
| 50 | 运行不存在 / 状态不允许该操作 |

## 4. 运行目录

```
runs/<run_id>/
├─ manifest.json          # manifest.schema.json
├─ events.jsonl           # events.schema.json, seq 从 0 连续递增
├─ checkpoints.sqlite     # LangGraph 检查点,适配层不得读取
├─ graph/structure.json   # 结构图(节点/边,带 confidence 与 evidence)
├─ evolution/             # git 热点、变更耦合、复杂度
├─ loops.json             # loops.schema.json
├─ cld.mmd  cld.svg       # 反馈图
├─ findings.md            # 按 goal 分章的结论
├─ keycode/<id>/          # 关键代码切片(含依赖闭包)
└─ decisions/int-001.json # decision.schema.json
kb/                       # 知识库(跨 run 共享)
├─ index.sqlite
└─ <run_id>/  knowledge_release.json  kb-0004/entry.json  kb-0004/snippet.py
```

## 5. 事件与人工检查点

阶段名固定为:`scan_boundary, build_graph, evolution, complexity, model_systems, verify_loops,
render_cld, draw_conclusions, extract_keycode, slice_closure, store_to_kb`。

阶段实现状态(2026-11-24):

| 阶段 | 状态 | 说明 |
| --- | --- | --- |
| `scan_boundary` | 已交付 | 文件、语言与文档清点 |
| `build_graph` | 已交付 | Python、TypeScript/TSX 符号级;Go、Java 文件级 |
| `evolution`、`complexity` | 未实现 | M4 治理扩展 |
| `model_systems` | 已交付 | 静态候选与 Modeler |
| `verify_loops` | 已交付 | 独立验证与轮次上限 |
| `render_cld` | 已交付 | 需要 Graphviz |
| `draw_conclusions` | 已交付 | 按 goal 分章 |
| `extract_keycode` | 已交付 | 评分与分类 |
| `slice_closure` | 已交付 | 知识复核与切片 |
| `store_to_kb` | 已交付 | 复用检查点后入库 |

检查点流程:

1. 内核写入 `interrupt` 事件,manifest 置 `status=paused`、`pending_interrupt=int-NNN`,进程以退出码 10 退出(或后台挂起)。
2. 适配层向人展示 `payload.prompt` 与 `items`,按 `options` 收集选择。
3. 适配层写出 `decision.json`,调用 `resume`。内核写入 `resumed` 事件并继续。
4. `edit` 必须携带 `edits`;`defer` 表示本次不处理,条目保持原状态。

两个固定检查点:

| 检查点 | kind | 处理对象 | 通过后 |
|---|---|---|---|
| 回路确认 | `confirm_loops` | 回路 id | 才允许渲染 CLD 与写结论 |
| 复用确认 | `confirm_kb_reuse` | 候选 kb id | 才允许入库;`reuse_level=copy` 必须经此确认 |

**过程展示**　适配层用 `status` 读取阶段状态，再用 `events --follow` 跟踪进度，以运行和事件序号去重。重连时使用 `--since-seq` 续读。阶段结束后由 `stage_done.payload.artifacts` 定位产物，暂停时由 `interrupt.payload.artifact_refs` 定位待审材料。回路详情展示来源、极性、四项验证和证据缺口，审查决定以 `interrupt_id` 关联。展示示例见架构第 14.2 节。四类知识的查询与版本返回格式见本页 M3 段落。

多模型明细由 `show RUN_ID verification` 返回。每个证据编号映射到当前提交的坐标，意见与反例引用相同的编号。以 run ID、loop ID 和 interrupt ID 关联人工决定。

## 6. 错误与警告码

错误(`E_*`,带 `retryable`):`E_TOOL_MISSING`、`E_TOOL_FAILED`、`E_SCHEMA_INVALID`、
`E_LLM_OUTPUT_INVALID`、`E_BUDGET_EXCEEDED`、`E_REPO_UNSUPPORTED`、`E_INTERNAL`。

警告(`W_*`):`W_UNCOVERED_SOURCE`（清点发现已登记扩展名的疑似源码未覆盖；按扩展名聚合，不宣称识别所有语言）、`W_LOW_CONFIDENCE_GRAPH`(Lua/Perl 或动态特性)、`W_LICENSE_UNKNOWN`、
`W_PARTIAL_BUILD`（T-091：Go/JDK 缺失时按文件告警并提示安装；保留已核对的路径、行区间和 blob 摘要，不生成该文件的切片或代码条目）、`W_NO_EVIDENCE_DROPPED`(无证据的回路已丢弃)。

## 7. 与 LangGraph、宿主适配的映射

| 契约概念 | LangGraph 侧 | 宿主适配侧 |
|---|---|---|
| run_id | `thread_id` | MCP 工具参数或资源路径;skills 模板原样传递 |
| 阶段事件 | 节点开始/结束时写 `events.jsonl` | 只读 MCP `events` 与 skills 进度提示;断线按 seq 续读 |
| `interrupt` | 图中断点,恢复时注入 decision | skills 展示确认并调用 CLI `resume`;MCP 只读,不写 decision |
| artifacts | 状态只存路径与 sha256 | 只读 `show` / `kb get`;不得写入运行目录 |
| 新鲜度 | manifest 的 commit | 与仓库 HEAD 比较后返回 `fresh`/`dirty`/`stale`/`unknown` |

MCP 服务只读,不生成分析、不写运行目录;分析入口仍为 CLI。宿主只获得产物目录的只读视图。pi 是首个宿主;T-050 至 T-054 验收 pi 一致性,通用层见 T-098、T-100。

## 8. Schema 之外的语义校验

- 回路必须是**一个简单环**(links 恰为环上的边,每个要素入度=出度=1)。
- 回路类型须等于 `-` 极性边数的奇偶(奇=B,偶=R)。
- delay 引用的 link、archetype 引用的 loop 必须存在。
- `events.jsonl` 的 `seq` 从 0 起连续。
- 领域样本的结束行号须大于或等于开始行号。集合检查另外核验仓库划分与重复样本。
