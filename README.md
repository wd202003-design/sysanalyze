# sysanalyze

sysanalyze 是面向源码与项目文档分析的垂直领域模型微调应用。它用系统科学描述项目的边界、结构、存量、流量和反馈回路，帮助维护者回答具体问题。例如，文档写着「失败后重试」，哪些实现分支会重试，哪些错误会直接返回？项目的目标是让维护者能从每条结论回到同一提交的文档条款和代码行，并把确认过的规范、架构、关键算法和业务逻辑存入知识库，供下一次变更复审。

**当前可以运行** Git 提交清点、Python 与 TypeScript/TSX 源码定位、Markdown 章节查询、静态回路候选提取、运行事件回放及监督样本校验。这些命令在本地运行，无需模型密钥。M2 还可通过冻结回放运行独立建模与验证、确认回路并生成反馈图。M3 可在人工复核后发布四类知识，按版本查证来源和检索切片。学生模型训练及真实试点价值验收仍待相应输入。[项目计划](docs/PLANS.md)

项目自身采用 [MIT 许可证](LICENSE)。参与开发请先阅读[贡献指南](CONTRIBUTING.md)。

## 快速开始

准备 Git 和 uv，在 sysanalyze 根目录执行以下命令。项目使用 CPython 3.13，具体版本由 [.python-version](.python-version) 固定。

```sh
uv sync --locked
uv run --locked sysanalyze schema validate examples/loops.example.json
uv run --locked sysanalyze dataset validate examples/domain_sample.example.json
```

两个命令成功时都有 `ok:true` 和空的 `errors`。`schema validate` 默认只核对契约；校验知识提案时可加 `--schema knowledge --repo /path/to/repo` 检查提案提交中的引用坐标。坐标存在不代表陈述已被证实。仓内示例使用虚构数据。检查自己的数据集时，将所有待检查的样本文件一次传给 `dataset validate`，它会检查证据区间是否重复标注，以及同一仓库是否跨训练、验证或测试集。[监督样本示例](examples/domain_sample.example.json)

## 演练从候选到反馈图

安装 Graphviz 后，运行 `uv run --locked python -m eval.m2_replay`。演练在临时 Git 仓库执行，输出四系列回放的候选与验证指标，并用新进程提交样例裁决。用自己的部署或试点标注复核时，可查看端点授权、续跑和评测说明。[M2 演练与验收](docs/m2.md)

## 演练团队知识库

运行 `uv run --locked python -m eval.m3_replay` 可复现两提交发布、10 个切片检查和旧知识失效。Go、JDK 分别提供 Go 与 Java 的语法解析。团队共享目录、最新代码条目协议及 CRM 验收状态见 [M3 验收记录](docs/m3.md)。

## 清点一个本地仓库

将下方路径换成已有提交且包含 Go、Python、Java 或 TypeScript 源文件的本地 Git 仓库根目录。运行产物目录须位于被分析仓库之外。

```sh
repo="/path/to/target-repo"
runs_dir="$(mktemp -d)"
uv run --locked sysanalyze run --repo "$repo" --goal learn --stage scan_boundary --runs-dir "$runs_dir"
```

从输出复制 `run_id`，在同一终端继续执行：

```sh
run_id="替换为上一步返回的 run_id"
uv run --locked sysanalyze status "$run_id" --runs-dir "$runs_dir"
uv run --locked sysanalyze events "$run_id" --runs-dir "$runs_dir"
```

`status` 返回运行清单，可查看固定的提交号及识别出的语言。`events` 每行输出一个 JSON 事件，`stage_done.payload.summary` 给出常规文件、已识别源码和文档数量。遇到已登记但没有适配器的疑似源码扩展名，清单中的 `repo.coverage_gaps` 会列出各扩展名的文件数，并发出一条非阻塞告警。清点读取已提交的 Git 树，跳过符号链接与子模块。文档计入 Markdown、reStructuredText、TXT 及无扩展名的 README。运行结束后，可在 `$runs_dir/$run_id/` 查看 `manifest.json` 与 `events.jsonl`。[CLI 协议与退出码](docs/cli.md)

## 按提交查证源码和文档

CRM 是首个 TypeScript 业务试点。下面两个阶段分别返回各自的运行 ID。给 `run` 增加 `--commit` 加完整 SHA-1，可对同一问题分别查证两个版本。

```sh
uv run --locked sysanalyze run --repo "$repo" --goal learn --stage build_graph --runs-dir "$runs_dir"
uv run --locked sysanalyze show GRAPH_RUN_ID evidence --symbol execute --title builder --runs-dir "$runs_dir"
uv run --locked sysanalyze run --repo "$repo" --goal learn --stage model_systems --runs-dir "$runs_dir"
uv run --locked sysanalyze show RULE_RUN_ID loops --runs-dir "$runs_dir"
```

结构图保存符号、测试回调、文档章节及覆盖缺口。静态规则给候选的每条影响边附上提交内的源码位置。CRM 的独立人工证据、用时和正确性容差用于验收 G1。[试点登记与评测](docs/pilot.md) · [结构图与规模基准](docs/structure.md)

## 领域微调如何评估

首个监督任务是按代码片段中主符号的职责，区分框架代码、算法代码和业务代码。每条样本关联仓库、提交、源码行区间、标签、判定理由、人工裁决记录与用途授权记录。当前校验器可检查这些字段和数据集划分；来源与授权须在真实样本入集前核验。

计划让 GPT、DeepSeek、Qwen 和 Gemini 针对相同证据独立判断，由维护者裁决分歧。训练后，在按仓库隔离的冻结测试集上比较原始基座、仅用人工样本微调、加入经裁决的多教师样本微调这三种结果，按语言报告三类代码的宏平均 F1、证据支持率和弃权率。首批训练数据与基座选择由 ISS-029 跟踪。[架构设计](docs/ARCH.md) · [问题清单](docs/ISSUES.md)

## 开发与贡献

`cli/` 提供 JSON 与 JSONL 命令入口，`orchestration/` 负责扫描和运行存储，`core/` 提供文件清点、数据集检查与共享校验器。机器契约在 `schemas/`，对应示例在 `examples/`。提交前可在仓库根目录运行：

```sh
uv run --locked python validate.py
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
```

需求与验收标准见[需求规格](docs/PRD.md)，实施顺序与依赖见[任务清单](docs/TASKS.md)。修改契约、提示词或语言适配器前，请查阅[贡献约定](AGENTS.md)。
