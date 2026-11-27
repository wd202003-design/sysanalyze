# 贡献指南

从[任务清单](docs/TASKS.md)选择一个任务，核对相关需求、架构和[仓库规则](AGENTS.md)。每个 PR 只处理一个问题；修复缺陷时，先补能复现问题的测试。涉及 CLI 或产物契约时，同步更新契约、示例、文档和负面用例。

## 提交前验证

在仓库根目录使用 CPython 3.13 和锁定环境：

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest
uv run --locked python validate.py
uv run --locked sysanalyze dataset validate examples/domain_sample.example.json
```

分支名使用 `类型/编号-简述`，提交遵循 Conventional Commits，并在正文关联任务或问题编号。PR 说明改了什么、为何需要、实际检查结果和未验证项。规则或提示词变更须附评测结果，不得为通过门禁修改真值。不要提交凭据、私有源码、运行产物或团队知识库内容。

## 许可边界

sysanalyze 自身采用 [MIT 许可证](LICENSE)。第三方依赖、被分析仓库及知识库中的代码切片保留各自的许可，不因被分析或入库而变为 MIT。引入第三方内容前须核实授权并保留所需声明；来源许可未知的切片只能作 `reference`，`copy` 必须经人工确认。
