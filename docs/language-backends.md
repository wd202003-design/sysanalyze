# S-03 语言后端核对

截至 2026-11-20，本机为 macOS arm64。以下实验使用独立的合成源码。源码由解析 API 作为数据接收，分析目标无需构建。研究覆盖 AST 能否定位声明与调用位置；调用目标解析和完整适配器另由 T-011、T-012、T-060、T-061、T-066 验收。

| 语言 | 本机结果 | 对建图的边界 |
| --- | --- | --- |
| Python | CPython 3.13.11 的 `ast.parse` 定位函数和调用行 | 声明区间可直接取自 AST。可重绑定名称、动态属性及运行时分派仍须按调用解析策略记录低置信度或缺口。[Python AST](https://docs.python.org/3.13/library/ast.html) |
| Go | Go 1.27.2 的 `parser.ParseFile` 从字符串构建语法树，`ast.Inspect` 可定位函数和调用；`PositionFor(pos,false)` 给出物理位置 | `SkipObjectResolution` 保留语法信息。接口分派、同名符号、构建标签与实际包选择另需类型和构建上下文。[go/parser](https://pkg.go.dev/go/parser#ParseFile) · [go/token](https://pkg.go.dev/go/token#FileSet.PositionFor) |
| Java | OpenJDK 25.0.2 的 `JavacTask.parse()` 解析单个内存源文件，`SourcePositions` 和行表定位方法调用 | 仅需解析阶段即可取得声明与调用位置。重载选择、跨类符号、反射与 DI 需要单独验证。首批试验关闭注解处理。[JavacTask](https://docs.oracle.com/en/java/javase/25/docs/api/jdk.compiler/com/sun/source/util/JavacTask.html) · [SourcePositions](https://docs.oracle.com/en/java/javase/25/docs/api/jdk.compiler/com/sun/source/util/SourcePositions.html) |
| C++ | Apple Clang 17.0.0 对无头文件的 C++17 样例执行 `-fsyntax-only`，AST 出现函数及调用节点 | 真实项目另需标记编译单元、宏、包含目录和语言选项对结果的影响。T-061 按编译数据库测试，缺失策略见 ISS-007。[Clang AST](https://clang.llvm.org/docs/IntroductionToTheClangAST.html) |
| TypeScript / TSX（CRM 试点） | CPython 3.13.11 加载两种语法，定位带类型注解的函数与带 JSX 的组件，损坏的输入触发语法树错误 | 解析固定提交的源码字节，无需加载项目插件与依赖。TS 与 TSX 分别选择对应语法。跨模块重导出、别名和动态分派需要符号分析。[Python 绑定](https://github.com/tree-sitter/py-tree-sitter) · [语法包](https://github.com/tree-sitter/tree-sitter-typescript) |

## 本机复现

在 sysanalyze 根目录运行，后续片段在同一 shell 复用临时目录。Go 编译的是下方固定探针。Java、C++ 与 TS 都使用片段中可见的测试文本。

~~~sh
probe_dir=$(mktemp -d)
.venv/bin/python - <<'PY'
import ast
root = ast.parse("def target(): pass\ndef caller():\n    return target()\n")
print([(type(n).__name__, n.lineno, n.end_lineno) for n in ast.walk(root)
       if isinstance(n, (ast.FunctionDef, ast.Call))])
PY
~~~

~~~sh
cat > "$probe_dir/probe.go" <<'GO'
package main
import ("fmt"; "go/ast"; "go/parser"; "go/token")
func main() {
    fs := token.NewFileSet()
    source := "package example\nfunc target() {}\nfunc caller() { target() }\n"
    file, err := parser.ParseFile(fs, "input.go", source, parser.SkipObjectResolution)
    if err != nil { panic(err) }
    ast.Inspect(file, func(n ast.Node) bool {
        switch n.(type) { case *ast.FuncDecl, *ast.CallExpr:
            fmt.Printf("%T %d\n", n, fs.PositionFor(n.Pos(), false).Line)
        }
        return true
    })
}
GO
GOCACHE="$probe_dir/go-cache" GOTOOLCHAIN=local GOWORK=off GO111MODULE=off GOPROXY=off GOTELEMETRY=off go run "$probe_dir/probe.go"
~~~

~~~sh
jshell -J-Djava.util.prefs.userRoot="$probe_dir/java-prefs" --execution local - <<'JAVA'
import java.net.URI;
import java.util.List;
import javax.tools.*;
import com.sun.source.tree.*;
import com.sun.source.util.*;
var file = new SimpleJavaFileObject(URI.create("mem:///Sample.java"), JavaFileObject.Kind.SOURCE) { public CharSequence getCharContent(boolean ignore) { return "class Sample {\nvoid target() {}\nvoid caller() { target(); }\n}"; } };
var task = (JavacTask) ToolProvider.getSystemJavaCompiler().getTask(null,null,null,List.of("-proc:none"),null,List.of(file));
var unit = task.parse().iterator().next();
var positions = Trees.instance(task).getSourcePositions();
new TreeScanner<Void,Void>() { public Void visitMethodInvocation(MethodInvocationTree node, Void unused) { System.out.println(node.getMethodSelect()+" at "+unit.getLineMap().getLineNumber(positions.getStartPosition(unit,node))); return super.visitMethodInvocation(node, unused); } }.scan(unit, null);
/exit
JAVA
~~~

~~~sh
printf '%s\n' 'void target() {}' 'void caller() { target(); }' |
  clang++ -x c++ -std=c++17 -fsyntax-only -Xclang -ast-dump - |
  rg 'FunctionDecl.*(target|caller)|CallExpr'
~~~

在锁定的项目虚拟环境中核对 TypeScript 的二进制兼容性和解析位置：

~~~sh
.venv/bin/python - <<'PY'
from tree_sitter import Language, Parser, LANGUAGE_VERSION, MIN_COMPATIBLE_LANGUAGE_VERSION
from tree_sitter_typescript import language_typescript, language_tsx

cases = [(language_typescript, b'export function f(x: number) { return x }'),
         (language_tsx, b'export function View(){return <p/>}')]
for grammar, source in cases:
    language = Language(grammar())
    assert MIN_COMPATIBLE_LANGUAGE_VERSION <= language.abi_version <= LANGUAGE_VERSION
    parser = Parser(language)
    root = parser.parse(source).root_node
    function = root.named_children[0].child_by_field_name('declaration')
    assert function and function.type == 'function_declaration' and not root.has_error
    name = function.child_by_field_name('name')
    assert name and name.text
    print(name.text.decode(), function.start_point.row + 1, language.abi_version)
    assert parser.parse(b'export function {').root_node.has_error
PY
~~~

Python 样例返回两个函数区间（第 1 行、第 2 至 3 行）和第 3 行的调用，Go 返回第 2、3 行的声明和第 3 行的调用，Java 输出 `target at 3`。Clang 输出 `target`、`caller` 与后者的 `CallExpr`。Python 的两种 TypeScript 语法分别输出 `f 1 14`、`View 1 14`。另用本地 Node 25.2.1、tree-sitter 0.21.1 和语法包 0.23.2 交叉检查过这两个最小语法样例。

### TypeScript 依赖决定

CRM 通过 Python 项目依赖运行。uv.lock 固定上游发布的 `tree-sitter==0.26.1` 与 `tree-sitter-typescript==0.23.2`。运行时接受 ABI 13 至 15，两个语法模块均报告 ABI 14。本机在 macOS arm64 完成安装和执行；锁文件同时包含 Linux x86-64 的 CPython 3.13 和 abi3 wheel。两包上游与本机发行物均标注 MIT，并附许可文本，分发保留版权声明。两者均附 `py.typed` 和类型声明。语法包的该发行版发布于 2024-11，后续升级时要用 CRM 的实际 TS 语法重跑一致性检查，记录无法解析的区间。[绑定发行信息](https://pypi.org/project/tree-sitter/0.26.1/) · [语法包发行信息](https://pypi.org/project/tree-sitter-typescript/0.23.2/)

## S-09 Go 与 Java 结构图语法核对

**2026-11-25：选择 T-092 的 tree-sitter 路径用于后续 Go、Java 结构图。** 普通 CPython 3.13.11、macOS arm64，在临时环境装入与项目锁定版本相同的 `tree-sitter==0.26.1`，其语言 ABI 范围为 13–15。下表的 `abi3` 是 Python 扩展的二进制兼容标签，和解析器实际加载的语言 ABI 是两项不同的检查。

| 语法包 | 上游发布、许可及 wheel | 语言 ABI 与实测节点 |
| --- | --- | --- |
| Go 0.25.0 | [上游发布](https://github.com/tree-sitter/tree-sitter-go/releases/tag/v0.25.0)于 2025-08；[wheel 清单](https://pypi.org/pypi/tree-sitter-go/0.25.0/json)为 `cp310-abi3`，内附 [MIT](https://github.com/tree-sitter/tree-sitter-go/blob/v0.25.0/LICENSE)。 | **15**，成功加载；`function_declaration` 定位声明，`call_expression.function` 取调用表达式。 |
| Java 0.23.5 | [上游发布](https://github.com/tree-sitter/tree-sitter-java/releases/tag/v0.23.5)于 2024-12；[wheel 清单](https://pypi.org/pypi/tree-sitter-java/0.23.5/json)为 `cp39-abi3`，内附 [MIT](https://github.com/tree-sitter/tree-sitter-java/blob/v0.23.5/LICENSE)。 | **14**，成功加载；`method_declaration` 定位声明，`method_invocation.name` 取调用名称。 |

两个上游核对时均未归档；采用时保留版权与许可文本，升级需重跑样例。两包都有 macOS arm64 和 manylinux x86-64/aarch64 wheel；Linux 本轮只核对发布文件，未运行。

[最小探针](../eval/s09_grammars.py)只解析固定字节，不执行 Go 或 Java。两种语言都得到 `target` 第 2 行、`caller` 第 3–6 行，且仅在第 5 行发现一次 `target()` 调用；第 4 行字符串中的同名文本不产生调用，损坏的声明触发语法树错误。复跑无需修改项目环境：

```sh
probe=$(mktemp -d)
uv venv --python .venv/bin/python "$probe/env"
uv pip install --python "$probe/env/bin/python" --only-binary :all: --no-deps \
  tree-sitter==0.26.1 tree-sitter-go==0.25.0 tree-sitter-java==0.23.5
"$probe/env/bin/python" eval/s09_grammars.py
```

**边界：** 调用点与语法名称可以取证，不等于已解析调用目标。Go 接口分派、Java 重载及虚方法不能仅凭同名匹配生成精确边。后续 T-092/T-066 应对启发式边标 `low`，对无法解析或语法损坏的输入报告缺口。本次不改 ADR-011 的文件级发布口径，不替换 T-091 原生切片或 `sysanalyze-symbol-v1`。

## Joern 核对范围

本机 PATH 中缺少 `joern` 和 `joern-parse`。核对官方前端列表得到 Go `GOLANG`、Python `PYTHONSRC`、Java 源码 `JAVASRC` 三个选择器。指定源码语言可避免混合仓库按文件数量自动选择前端。官方示例命令形如 `joern-parse <source-dir> --language PYTHONSRC`。Java 字节码前端的选择器为 `JAVA`。[Joern 前端列表](https://docs.joern.io/frontends/)

Joern 的 `c2cpg` 前端基于 Eclipse CDT，支持 C 和 C++，前端列有 `--compilation-database`。缺失头文件或预处理错误可能在语法树中产生 problem nodes。Joern 在本机的版本、各语言启动依赖、离线运行及归一化后调用边的覆盖率仍待 ISS-023 的沙箱实测。实验表中的 Clang 成绩只属于 Clang。[c2cpg 官方说明](https://github.com/joernio/joern/blob/master/joern-cli/frontends/c2cpg/README.md)
