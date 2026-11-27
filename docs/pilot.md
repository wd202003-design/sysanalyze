# CRM 试点登记与证据可定位率（S-06、T-014、T-019）

CRM 试点要检验维护者能否在同一 Git 提交查到规则、实现和反例。为记录独立查证结果，新增独立版本 1.0 的 `evidence_gold` 输入契约。原有运行、知识库与训练样本契约均可继续使用。评测只在本地读取已生成的结构图与维护者冻结的真值，原文留在目标仓库。

## 登记

| 项目 | 当前记录 |
| --- | --- |
| 仓库 | 用户指定的本地 Git 仓库 `crm` |
| 快照 | 第一父提交 `c26a08d63db7d22e86bcdfe76872c86c7f640ea1`，随后为 `d585dc3b1b3b1cc6d991efebf81311b8538644f2` |
| 已确认查证题 `crm-builder-draft` | Agent builder 在哪些条件下允许保存草稿？文档与测试是否一致？用户已确认按 TypeScript 业务范围查证 |
| 输入范围 | 较新提交有 449 个 TS、295 个 TSX、371 个 Markdown 和 10 个 Python 路径。Python 文件均属于仓内的 skill-creator 辅助工具。业务查证题涉及 TypeScript 和 Markdown |
| 查证入口 | 两个提交均包含 `apps/agent/agent/subagents/agent_builder/tools/save_agent_draft.ts`、`apps/agent/test/custom-agent-runtime.spec.ts` 及 `docs/agent.md` 第 213 行开始的 Team-agent builder and runner 章节。三个文件的 Git blob 均随提交变化 |
| G1 状态（2026-11-20） | 用户确认两个提交尚无独立人工基线记录。工程实测已归档，业务准确率与节省用时均待评估，G1 待人工验收。 |
| 待维护者登记 | 各提交独立答案与反例、源码和文档证据、人工查证秒数、裁决记录、允许用途、最低样本量、正确性容差和预算（ISS-005、ISS-032） |

提交与路径由 Git 提交树定位，入口供人工查找。维护者应在看系统输出前确定问题、独立核查两个快照、分别冻结真值和用时。跨版本分别报告结果，同一仓库归入同一数据划分。人工真值、仓内原文及个人信息保存在获准工作区，仓库内的 JSON 示例使用虚构数据。

## 两个提交的工程验收

| 提交 | 图节点 | 图边 | 覆盖告警 | 静态回路候选 |
| --- | ---: | ---: | ---: | ---: |
| `c26a08d6` | 7,648 | 6,574 | 673 | 0 |
| `d585dc3b` | 7,771 | 6,683 | 683 | 1 |

两次均以只读 Git blob 执行 `build_graph` 和 `model_systems`。候选带源码区间，等待独立验证。两个提交各有 8 个 TS/TSX 文件无法完整解析，文件保留模块级位置；新提交另有 654 个文件标出调用目标未解析。图边包括包含关系，数值不能当作业务调用数。固定新提交重新建图，两次结构图逐字节相同，SHA-256 为 `12609d6b90b37e0a74eeec75be61ecc4e6f68073f4717bb922d399d71dc9ac9f`。

复现时将 `REPO` 换为 CRM 仓库根，将 `COMMIT` 换为登记中的完整提交。每个阶段独立生成运行 ID，可用 `show` 查阅其产物。

```sh
uv run --locked sysanalyze run --repo REPO --commit COMMIT --goal learn --stage build_graph --runs-dir ./runs/crm-m1
uv run --locked sysanalyze run --repo REPO --commit COMMIT --goal learn --stage model_systems --runs-dir ./runs/crm-m1
```

图、规则与查询覆盖属于工程验收，独立标注与容差冻结后另行评估业务正确性与查证用时。Python 的 20 个合成规则回归例覆盖 3 个阳性、17 个阴性；3 个阳性检出、17 个阴性未触发，18 个源码区间可定位。TypeScript 集合准入规则的合成回归另有 2 个阳性、29 个阴性，结果为 TP=2、FP=0、FN=0，4 个 guard/写入区间均与预期一致。实际序列化产物由 `sysanalyze-static-rules` 1.0 生成。

## 辅助查证时查询坐标

在独立人工基线冻结后，可用同一查证题测试辅助流程。一次查询可以同时返回源码符号和文档章节。以下命令在项目根目录运行，使用配套虚构结构图即可验证。

~~~sh
uv run --locked python -m eval.lookup examples/structure.example.json --symbol delay --title "Retry policy"
~~~

结果包含提交号、节点名称、仓库相对路径和含首尾行的证据区间。在上述示例中会找到 `docs/retry.md` 第 1 至 5 行和 `retry.py` 第 3 至 6 行。`--path` 可指定文件或目录；`--symbol` 对类和函数名做子串匹配，`--title` 对章节标题做子串匹配，忽略大小写。两个名称过滤器同时提供时合并两类命中，再按路径过滤。仅指定路径时也返回已索引的文件与模块节点。结果按路径和行号排序，`--limit` 默认各显示前 50 条命中及覆盖告警，`total` 和 `warning_count` 保留完整计数。`coverage_warnings` 包括查询路径下解析器报告的缺口，可用于解释一侧缺失的结果。

## 运行索引覆盖评测

在项目根目录执行下面的命令。第一个路径指向该次运行登记的结构图，第二个路径指向同一提交、同一查证题的独立标注。标注文件的字段可对照[契约](../schemas/evidence_gold.schema.json)和[虚构示例](../examples/evidence_gold.example.json)。

~~~sh
uv run --locked python -m eval.evidence_recall /path/to/graph/structure.json /path/to/reviewed-gold.json
~~~

首次验证命令可传入 `examples/structure.example.json` 和 `examples/evidence_gold.example.json`，两份虚构示例对应同一提交。

每个标注锚点记录源码函数、类的局部名称或文档章节标题及证据行号。索引中类型、名称、仓库相对路径均一致，且节点包含标注的完整闭区间，才计为命中。整文件节点无法替代符号或章节。每类召回率为命中锚点数除以该类全部锚点数，单侧问题缺少的一侧报告分母 0 和 `null`，同时列出遗漏项。输出记录运行使用的索引生产者、提交、题号、裁决引用及人工用时。

该数值衡量独立标注的证据能否在完整索引中定位。验证查证答案、反例、检索排序和节省的时间需要后续的逐题结果与人工裁决。空标注、重复锚点、非法行区间、契约不合规和提交不匹配均返回退出码 30。现阶段 CRM 尚待冻结人工真值，G1 待审。

独立裁决封存后，维护者可对照[系统侧试点观察](pilot-observations.md)核查两个快照的条件、反例和测试范围。
