# 结构图契约与存储基准

## ISS-012 与 T-013

适配器、证据索引和回路规则需要共享可校验的节点、关系及其源码位置。新增独立的 `structure` 1.0 契约，使用运行目录中的 `graph/structure.json`。原有 manifest 和事件通过既有产物引用关联结构图，已有运行可按原契约读取。

结构图固定到一个完整 Git SHA-1。节点记录种类、名称和源码或文档区间，边记录方向、类型、置信度以及该关系的证据区间。所有区间均相对被分析仓库根目录，行号从 1 起算且包含两端。告警保存发生缺口的仓库相对路径及可供程序处理的原因。

节点类型为文件、模块、类、函数或文档章节。节点 ID 是图内唯一的不透明字符串。当前边使用 `contains`（容器指向成员）与 `calls`（调用方指向候选目标）。语法结构可精确定位，调用目标的保守推断应标为 `low`。证据给出关系出现的位置，同一对端点可有多个调用位置。消费方通过顶层 `commit` 回到该版本核对文件与行号。导入及读写关系留待相应适配器引入时评审契约版本。

校验器检查端点存在、区间有序及规范路径，拒绝重复节点 ID、同一对端点在同类关系和同一区间的重复边、包含关系成环、同文件同原因的重复告警。递归调用可以成环。空图可承载覆盖缺口，覆盖率评测须同时查看告警。按图运行的算法可通过 `core.structure.to_graph(document, validator)` 得到 NetworkX 有向多重图，保留不同证据位置的并行边。[机器契约](../schemas/structure.schema.json) · [虚构图例](../examples/structure.example.json)

## S-08 图存储候选复核

**结论（2026-11-25）：保留经校验的 JSON 为权威产物，NetworkX 只作按需构造的算法视图，不引入图数据库。** 下表区分上游维护状态与本机安装版本。发行记录只证明有维护活动，不代表支持期限。

| 候选 | 上游维护与许可证 | 在本项目中的使用方式与取舍 |
| --- | --- | --- |
| NetworkX | [发行记录](https://networkx.org/documentation/stable/release/index.html)列有 3.7；本机仍锁 3.6.1。[许可证](https://raw.githubusercontent.com/networkx/networkx/networkx-3.7/LICENSE.txt)为 BSD-3-Clause，分发须保留声明。 | CPython 进程内的 [MultiDiGraph](https://networkx.org/documentation/stable/reference/classes/multidigraph.html) 可为同端点保留多条带证据的边，不负责持久化。保留。 |
| SQLite 核心 | [发行记录](https://sqlite.org/changes.html)列有 3.54.1；本机 `sqlite3` 使用 3.50.4。核心属于[公有领域](https://sqlite.org/copyright.html)，不据此推定第三方扩展的许可。 | [无需服务进程](https://sqlite.org/serverless.html)；边表按证据位置保留各条边，[递归 CTE](https://sqlite.org/lang_with.html) 可查询可达节点。若需跨多次查询复用索引，优先实测；索引必须能由 JSON 重建。当前不建索引。 |
| Kùzu 原上游 | [上游仓库](https://github.com/kuzudb/kuzu)于 2025-10-10 归档、只读；[MIT](https://github.com/kuzudb/kuzu/blob/master/LICENSE)。 | [Python 绑定](https://github.com/kuzudb/kuzu/tree/master/tools/python_api/src_py)可在进程内打开本地库。即便嵌入方式合适，也不新增已归档的依赖；此判断不涵盖社区分支。 |
| Neo4j Community Edition | [发行记录](https://neo4j.com/release-notes/database/)与 [CE 2026.10.2 包元数据](https://repo.maven.apache.org/maven2/org/neo4j/neo4j/2026.10.2/neo4j-2026.10.2.pom)表明仍在发布；[引擎许可](https://neo4j.com/licensing/)为 GPLv3，不等同于客户端许可。 | 官方 [Python 驱动](https://neo4j.com/docs/python-manual/current/connect/)连接运行中的数据库；[直接嵌入](https://neo4j.com/docs/java-reference/current/java-embedded/)面向 JVM。当前没有需单独部署服务的查询负载，不选。 |

**本地核验。** 将[虚构图例](../examples/structure.example.json)经 `to_graph` 校验并构图（4 节点、3 边）；另把同一份边投影到内存 SQLite。两者均保留 `mod → fn` 的 `contains`（第 3–6 行）与 `calls`（第 7 行）。以 `mod` 为起点并计入起点，两者的可达节点均为 `fn`、`mod`。SQLite 查询如下：只对节点去重，不以端点对为边表唯一键。本例证明查询语义，不是数据库性能或迁移测试。

```sql
WITH RECURSIVE reach(n) AS (
  VALUES ('mod') UNION SELECT dst FROM edge JOIN reach ON edge.src = reach.n
) SELECT n FROM reach ORDER BY n;
```

规模判断沿用下述 S-05 稀疏图基准。只有 T-071 在真实负载下观察到内存或查询耗时超出预算，才比较 SQLite 索引与当前路径；ISS-026 仍开放。

## S-05 合成规模基准

在仓库根目录执行，每个规模单独启动进程：

```sh
uv run --locked python -m eval.graph_benchmark 1000
uv run --locked python -m eval.graph_benchmark 10000
uv run --locked python -m eval.graph_benchmark 100000
```

在 Darwin arm64、CPython 3.13.11、NetworkX 3.6.1 上测量。每个函数节点有两个不同位置的调用指向下一个函数，末节点无出边。耗时包含 JSON Schema、跨记录语义校验以及 NetworkX 构建。峰值 RSS 按整个进程计，包含 Python、输入文档、JSON 编码占用以及图实例。每档单次测量。

| 节点 | 有证据的边 | 紧凑 JSON 字节数 | 校验与构建（秒） | 进程峰值 RSS（MiB） |
| ---: | ---: | ---: | ---: | ---: |
| 1,000 | 1,998 | 351,106 | 0.200 | 69.3 |
| 10,000 | 19,998 | 3,598,662 | 2.060 | 97.6 |
| 100,000 | 199,998 | 36,884,258 | 20.986 | 401.7 |

当前实现可承载表内规模的稀疏结构图。ISS-026 可据此为试点选用内存图；真实仓库的源码解析、复杂依赖密度、回路搜索与并行运行的内存占用仍需 T-071 测量。NFR-03 以十万**源码行**的端到端耗时验收，表中节点数仅表示图规模。[基准脚本](../eval/graph_benchmark.py)

NetworkX 的多重边用于保留调用位置。运行库沿用 BSD-3-Clause，开发用 typeshed 的类型声明沿用 Apache-2.0，均在 PyPI 持续发布；项目用 uv.lock 固定与类型声明匹配的版本。分发须保留依赖许可声明，项目自身许可证由 ISS-004 跟踪。[NetworkX 发行与许可](https://pypi.org/project/networkx/3.6.1/) · [多重有向图接口](https://networkx.org/documentation/stable/reference/classes/multidigraph.html) · [类型声明发行与许可](https://pypi.org/project/types-networkx/)
