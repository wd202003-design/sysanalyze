import pytest

from core.source_index import build_structure
from core.validation import ContractValidator

COMMIT = "a" * 40


def test_typescript_declarations_match_golden_ranges_and_ownership() -> None:
    source = b"""// class Imaginary { fake() {} }
const text = "function never() {}";
export function found(): string { return text; }
class Service {
  lookup(id: number) { return id; }
  action = (id: number) => id;
}
export default defineTool({
  async execute(input: string, ctx: Context) {
    await ctx.save(input);
  }
});
const first = () => 1, second = function named() { return 2; };
"""
    graph = build_structure(COMMIT, [("src/tool.ts", source)])
    assert ContractValidator.bundled().validate("structure", graph) == []
    assert [
        (n["kind"], n["name"], n["span"]["start_line"], n["span"]["end_line"])
        for n in graph["nodes"]
    ] == [
        ("module", "src/tool.ts", 1, 13),
        ("function", "found", 3, 3),
        ("class", "Service", 4, 7),
        ("function", "lookup", 5, 5),
        ("function", "action", 6, 6),
        ("function", "execute", 9, 11),
        ("function", "first", 13, 13),
        ("function", "second", 13, 13),
        ("function", "named", 13, 13),
    ]
    names = {n["id"]: n["name"] for n in graph["nodes"]}
    assert len(names) == len(graph["nodes"])
    assert {
        (names[e["source"]], names[e["target"]])
        for e in graph["edges"]
        if names[e["source"]] == "Service"
    } == {("Service", "lookup"), ("Service", "action")}
    assert graph["warnings"] == [
        {"path": "src/tool.ts", "reason": "TypeScript call targets were not resolved"}
    ]
    assert all(e["kind"] == "contains" and e["confidence"] == "high" for e in graph["edges"])
    assert "tree-sitter." in graph["producer"]["version"]


def test_tsx_uses_jsx_grammar_and_physical_lines() -> None:
    source = """export const 页面 = (p: Props) => (\r\n  <aside>{p.title}</aside>\r\n);\r\n"""
    graph = build_structure(COMMIT, [("components/README.tsx", source.encode())])
    assert graph["warnings"] == []
    n = next(n for n in graph["nodes"] if n["kind"] == "function")
    assert (n["name"], n["span"]["start_line"], n["span"]["end_line"]) == ("页面", 1, 3)


def test_test_registration_is_a_syntactic_callback_only() -> None:
    source = b"""const note = "it('ignored', () => {})";
// it("ignored", () => {})
describe("builder", () => {
    it("saves draft", async () => {
        await run();
    });
    test.skip('later', () => {});
    client.it("method", () => {});
    it(dynamicName, () => {});
    it("no callback", 42);
});
"""
    graph = build_structure(COMMIT, [("app/custom-agent.spec.ts", source)])
    names = {n["id"]: n["name"] for n in graph["nodes"]}
    matches = [n for n in graph["nodes"] if n["kind"] == "function"]
    assert [(n["name"], n["span"]["start_line"], n["span"]["end_line"]) for n in matches] == [
        ("describe: builder", 3, 11),
        ("it: saves draft", 4, 6),
        ("test.skip: later", 7, 7),
    ]
    assert {(names[e["source"]], names[e["target"]]) for e in graph["edges"]} == {
        ("app/custom-agent.spec.ts", "describe: builder"),
        ("describe: builder", "it: saves draft"),
        ("describe: builder", "test.skip: later"),
    }
    regular = build_structure(COMMIT, [("app/production.ts", source)])
    assert [n["kind"] for n in regular["nodes"]] == ["module"]


@pytest.mark.parametrize(
    "source,reason",
    [
        (b"export function hidden(;", "TypeScript syntax could not be parsed completely"),
        (b"class \xff {}", "TypeScript source is not UTF-8"),
    ],
)
def test_incomplete_typescript_yields_only_locatable_gap(source: bytes, reason: str) -> None:
    graph = build_structure(COMMIT, [("bad.ts", source)])
    assert [n["kind"] for n in graph["nodes"]] == ["module"]
    assert graph["warnings"] == [{"path": "bad.ts", "reason": reason}]
