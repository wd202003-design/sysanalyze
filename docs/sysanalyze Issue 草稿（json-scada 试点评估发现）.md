# sysanalyze Issue 草稿（json-scada 试点评估发现）

被测版本 sysanalyze `6a83362`（2026-11-30）· 试点对象 riclolsen/json-scada `6f57ca2` · 2026-12-01 · 草稿，提交前请维护者确认编号、严重度与出处

以下 5 条为新问题（编号从 ISS-049 起），另有 1 条对既有 ISS-010 的补充。所有复现步骤已在一个干净的合成仓库上跑通，不依赖 json-scada。

## 总览（可直接并入 ISSUES.md 的行）

| ID | 问题 | 影响 | 建议动作 | 严重度 | 状态 | 关联 |
| --- | --- | --- | --- | --- | --- | --- |
| ISS-049 | 清点阶段静默丢弃不支持语言的源码文件，没有任何告警 | 覆盖缺口不可见；真实仓库中可有四成以上源码不在分析范围而用户无从知晓 | 清点输出「未覆盖源码」并按扩展名统计，写入 manifest 与事件 | 高 | 待修复 | ADR-018、ISS-046 |
| ISS-050 | `schema validate` 不核对证据，伪造的证据区间也返回 ok；`kb scope` 才会拒绝，且错误信息不指明条目 | ok 易被误读为已核对 | 提供带 `--repo` 的核对，或在 ok 中注明未核对；错误信息带条目 id 与路径 | 中 | 待修复 | cli.md、T-029 |
| ISS-051 | 校验命令靠文件名推断 schema | 文件名不含约定关键词即无法校验 | 增加 `--schema` 参数，并支持按文件内容推断 | 低 | 待修复 | cli.md |
| ISS-052 | 知识条目无法表达「仅文档主张 / 已由代码验证 / 与实现冲突」 | 两类条目在库中无法区分，检索与复用时可信度被混淆 | 条目增加可选 `assurance` 字段 | 中 | 待设计 | ISS-010、ISS-024 |
| ISS-053 | 提取阶段没有文档覆盖记账 | 对已引用文档的遗漏（只读了一部分）无法被系统发现 | 记录每份被引用文档已考虑的章节，未考虑章节进入复核清单 | 中 | 待设计 | ISS-024、T-023 |
| ISS-010（补充） | 知识条目 schema 禁止扩展字段，下游无法附加元数据 | 归类、验证状态等只能放在系统外的旁路文件 | 见下文第 6 条 | 高 | 待决策 | ISS-010 |

---

## ISS-049 清点阶段静默丢弃不支持语言的源码文件

**严重度**：高 · **类别**：C 架构与技术

**现象**

`scan_boundary` 的摘要只给出被识别的源码数量。扩展名属于常见编程语言、但没有适配器的文件既不被分析，也不出现在摘要、`status` 或 `events` 里。用户无法得知覆盖缺口。

**复现步骤**

```
git init demo && cd demo
printf 'hi\n' > README.md
printf 'print(1)\n' > a.py
printf 'class A {}\n' > B.cs
printf 'function f(){}\n' > c.js
git add . && git commit -m init
runs_dir="$(mktemp -d)"
uv run --locked sysanalyze run --repo "$PWD" --goal learn --stage scan_boundary --runs-dir "$runs_dir"
# 复制返回的 run_id
uv run --locked sysanalyze events "$run_id" --runs-dir "$runs_dir"
uv run --locked sysanalyze status "$run_id" --runs-dir "$runs_dir"
```

**实际结果**

`stage_done` 摘要为 `4 tracked regular files, 1 source files, 1 documents`，`repo.languages` 为 `["python"]`。`B.cs` 与 `c.js` 没有任何提示。

**真实仓库对照**（json-scada `6f57ca2`）：按扩展名统计有 972 个源码类文件，清点识别 556 个，其余 416 个（C# 190、JS 177、MJS 14、Vue 35）完全未出现。继续跑 `build_graph`，595 条覆盖告警中没有一条涉及 `.cs` 或 `.js`；Go、Java 的告警只说明「仅文件级证据」。

**期望**

清点阶段把「疑似源码但无适配器」的文件按扩展名统计后报告，例如 `2 source-like files not covered: .cs=1, .js=1`，同时写入 manifest（如 `repo.coverage_gaps`）并发出非阻塞告警事件。是否把这些语言纳入支持是另一个问题，此处只要求缺口可见。

**影响**

维护者会把「分析完成」理解为「仓库已分析」。ADR-018 要求逐语言覆盖档，未覆盖语言应当是覆盖档中的显式一档，而不是缺席。

**验收标准**

- 含 `.cs`、`.js` 的合成仓库在清点后，摘要与 manifest 都能看到未覆盖扩展名及文件数。
- 不改变现有退出码，也不阻塞后续阶段。
- 增加一条回归例，覆盖「有未覆盖语言」与「没有未覆盖语言」两种情况。

---

## ISS-050 `schema validate` 不核对证据，`kb scope` 的错误信息不具体

**严重度**：中 · **类别**：B 契约与数据

**现象**

`schema validate` 只做结构校验。一个指向不存在的文件、第 9000 行的证据区间也返回 `ok:true`。同一份文件交给 `kb scope` 才被拒绝，而错误信息 `Missing knowledge evidence coordinate.` 没有指出是哪个条目、哪条路径。

**复现步骤**

沿用上一条的 `demo` 仓库，把 `HEAD` 的 SHA 填入下面的 `knowledge.json`：

```
{"schema_version":"1.0","repository":"demo/demo","commit":"<HEAD SHA>","previous":null,
 "producer":{"name":"manual","version":"0","model":"none"},
 "items":[{"id":"kb-0001","kind":"specification","statement":"示例","scope":"demo","exceptions":[],
  "evidence":[{"kind":"doc","span":{"path":"nope.md","start_line":9000,"end_line":9001},"note":"n"}],
  "counterevidence":[],"topics":["demo"],"confidence":"medium"}]}
```

```
uv run --locked sysanalyze schema validate knowledge.json
uv run --locked sysanalyze kb scope --repo "$PWD" --knowledge knowledge.json
```

**实际结果**

第一条返回 `{"ok":true,"errors":[]}`；第二条返回 `E_SCHEMA_INVALID`，信息为 `Missing knowledge evidence coordinate.`。把 `path`/行号改回 `README.md` 的 1 到 1 行后，两条都通过。

**期望**

两种校验的分工应当明确：结构校验的 `ok` 不应被读作「证据已核对」。

**建议修复**

- 给 `schema validate` 增加可选 `--repo`，提供时核对证据的路径与行区间。
- 或在输出中增加字段（如 `evidence_checked:false`）说明未核对。
- `kb scope` 等的错误信息带上条目 id、证据序号与路径。

**验收标准**

上述伪造样例在带 `--repo` 时返回失败，错误信息包含 `kb-0001` 与 `nope.md`。

---

## ISS-051 校验命令靠文件名推断 schema

**严重度**：低 · **类别**：B 契约与数据

**复现步骤**

```
cp knowledge.json p.json
uv run --locked sysanalyze schema validate knowledge.json   # ok:true
uv run --locked sysanalyze schema validate p.json           # cannot infer schema for p.json
```

**影响**

内容完全相同的文件，仅因文件名不同而无法校验。临时文件、带日期的文件名都会触发。

**建议修复**

增加 `--schema <name>` 显式指定；未指定时可按 `schema_version` 与顶层字段推断，推断不唯一时再报错并列出候选。

**验收标准**

`p.json` 加 `--schema knowledge` 校验通过；文档注明推断规则。

---

## ISS-052 知识条目无法表达「文档主张 / 已验证 / 冲突」

**严重度**：中 · **类别**：B 契约与数据

**现象**

知识条目只有这些字段：`code`、`confidence`、`counterevidence`、`evidence`、`exceptions`、`id`、`kind`、`scope`、`statement`、`topics`。设计文档说明只有文档证据时应保留主张并注明实现待证（出处请维护者核对），但 schema 没有字段承载这个状态，只能靠 `confidence` 侧面表达。

**试点观察**

对 json-scada 的 14 条候选，用代码逐条核对后结果为：已验证 7、已验证但不完整 2、部分验证 3、仅文档 2，没有被推翻的。这五类在条目里完全看不出区别，一条只有 README 作证的主张和一条已对照代码验证的行为，在库中同样显示为 `medium` 或 `high`。

**期望**

检索和复用时能按保证程度过滤，复审时能优先处理仅文档的条目。

**建议修复**

增加可选字段 `assurance`，取值 `claimed`（仅文档或归纳）、`verified`（已被代码证据验证）、`conflicting`（文档与实现冲突）；`verified` 时要求至少一条代码类证据，冲突时两侧证据并列保留。证据失效时 `verified` 回落为待复核。此项依赖 ISS-010 的扩展字段策略。

**验收标准**

`kb search` 可按 `assurance` 过滤；示例数据覆盖三种取值；旧条目缺省视为 `claimed`。

---

## ISS-053 提取阶段没有文档覆盖记账

**严重度**：中 · **类别**：C 架构与技术

**现象**

条目引用一份文档的某些章节后，系统不记录这份文档里还有哪些章节没被考虑。遗漏无法被发现，只能靠人抽查。

**试点观察**

对 json-scada 的 `src/mongofw/README.md`，提取只读了前 45 行，条目描述了 UDP 单向复制，却漏了第 50 行起的「UDP authentication」一节（共享密钥加 HMAC-SHA-256 签名）。该遗漏是后续用代码核对时才发现的，系统自身没有任何提示。

**说明与限度**

这个案例出自人工式提取流程。sysanalyze 自带的 Extractor 是否存在同样的漏读，我们没有测试，因此本条不是缺陷报告，而是一个待评估的风险。

**建议修复**

- 对每份被条目引用的文档，记录已考虑的章节占比。
- 未被任何条目或明确弃权覆盖的章节，进入复核清单并提示「可能有遗漏」。
- 评测集中增加「文档中明确写出但未被提取的行为数」这一召回指标，与 ISS-024 一并评估。

**验收标准**

一份有 N 个章节、条目只引用其中 k 个的文档，复核包能列出其余 N−k 个章节；对上述 README 样例，应提示第 50 行起的认证章节未被考虑。

---

## 6. ISS-010 补充：知识条目 schema 禁止扩展字段

**说明**：ISS-010 已登记并待决策，这里补充一个实际使用场景与可复现样例，供决策参考。

**复现步骤**

在 ISS-050 的合法 `knowledge.json` 里把证据改回 `README.md` 的 1 到 1 行，再给条目加一个字段：

```
"product_direction": "x"
```

```
uv run --locked sysanalyze schema validate knowledge.json
```

**实际结果**

`{"ok":false,"errors":["items/0: failed properties/items/items/additionalProperties"]}`

**场景**

在试点中需要给条目附加产品方向、保证程度（见 ISS-052）、复核人备注等元数据，只能放在系统外的旁路文件里，两边靠条目 id 手工对应，版本一变就容易错位。

**选项**

- 放宽为消费者忽略未知字段，与「次版本只增可选字段」的文档约定一致。
- 保持严格，但提供官方的 `extensions` 对象或 `x-` 前缀字段，校验器只校验命名空间而不校验内容。
- 保持现状，规定产物与消费者锁定同一版本，并明确旁路文件的推荐格式。

**建议**

优先选第二项：既保留对未知顶层字段的严格检查，又给下游留出受控的扩展点。

---

## 附：复现环境

- sysanalyze `6a8336240527b8c1b5a712486c768bb0473ad445`（2026-11-30），按 README 用 `uv sync --locked` 安装，CPython 3.13。
- 缺陷 049 至 051 与 ISS-010 补充均在上述合成仓库上复现；对 json-scada 的数字来自同一命令在其 `6f57ca2` 提交上的运行。
- 测试机未安装 Go 工具链，因此 Go 文件仅有文件级证据，这是环境限制，未计入缺陷。
