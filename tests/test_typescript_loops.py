import json
from pathlib import Path

import pytest

from core.typescript_loops import detect_typescript_loops
from core.validation import ContractValidator

SIMPLE = """function admit(items: number[]) {
  const seen = new Set<number>();
  for (const item of items) {
    if (seen.size >= 2) { throw Error("full"); }
    seen.add(item);
  }
}
"""
BRANCHED = """export function route(items: Item[], previous: string[]) {
  const saved = new Set(previous);
  for (const event of items) {
    if (event.type === "persist") {
      if (saved.size >= 3) throw new Error("limit");
      saved.add(event.key);
    }
  }
}
"""


@pytest.mark.parametrize(
    ("path", "source", "guard", "write"),
    [("lib.ts", SIMPLE, 4, 5), ("component.tsx", BRANCHED, 5, 6)],
)
def test_admission_detects_only_grounded_balancing_candidates(path, source, guard, write):
    warnings = []
    records = detect_typescript_loops([(path, source.encode())], warnings=warnings)
    assert warnings == []
    assert len(records) == 1
    record = records[0]
    assert (record["type"], record["pattern"], record["confidence"], record["status"]) == (
        "B",
        "other",
        "low",
        "candidate",
    )
    assert [link["polarity"] for link in record["links"]] == ["-", "+"]
    assert [link["evidence"][0]["span"] for link in record["links"]] == [
        {"path": path, "start_line": line, "end_line": line} for line in (guard, write)
    ]
    assert "persist" not in json.dumps(record)
    example = Path(__file__).resolve().parents[1] / "examples/loops.example.json"
    envelope = json.loads(example.read_text())
    envelope.pop("archetypes", None)
    envelope["loops"] = records
    assert not ContractValidator.bundled().validate("loops", envelope)


@pytest.mark.parametrize(
    "source",
    [
        SIMPLE.replace('throw Error("full")', 'console.log("full")'),
        SIMPLE.replace("seen.add", "other.add"),
        SIMPLE.replace("seen.add(item);", "seen.add(item); seen.clear();"),
        SIMPLE.replace("seen.add(item);", "seen.add(item); seen.delete(item);"),
        SIMPLE.replace("seen.add(item);", "seen.add(item); seen = new Set();"),
        SIMPLE.replace("seen.add(item);", "continue; seen.add(item);"),
        SIMPLE.replace("seen.add(item);", "return; seen.add(item);"),
        SIMPLE.replace("for (const item of items)", "if (true)"),
        SIMPLE.replace("of items", "in items"),
        SIMPLE.replace("seen.size >= 2", "seen.size >= 0"),
        SIMPLE.replace("seen.size >= 2", "seen.size > 2"),
        SIMPLE.replace("seen.add(item);", "seen.add(item); break;"),
        SIMPLE.replace("if (seen.size", "if (true) return; if (seen.size"),
        SIMPLE.replace("if (seen.size", "if (1 === 1) throw Error(); if (seen.size"),
        SIMPLE.replace("if (seen.size", "if (flag) { return; } else { continue; } if (seen.size"),
        SIMPLE.replace(
            "const seen = new Set<number>();", "const seen = new Set<number>(); const other = seen;"
        ),
        SIMPLE.replace("const seen = new Set<number>();", "const seen = createCollection();"),
        SIMPLE.replace("  const seen = new Set<number>();\n", "").replace(
            "of items) {", "of items) { const seen = new Set();"
        ),
        SIMPLE.replace("seen.add(item);", "void (() => { seen.add(item); });"),
        SIMPLE.replace(
            'if (seen.size >= 2) { throw Error("full"); }',
            "/* if (seen.size >= 2) throw Error(); */",
        ),
        SIMPLE.replace("seen.add(item);", '"seen.add(item)";'),
        BRANCHED.replace('event.type === "persist"', "false"),
        BRANCHED.replace("    }\n  }", "    }\n    return;\n  }"),
        "const Set = custom.Collection;\n" + SIMPLE,
        "class Set<T> { size = 0; add(x:T) {} }\n" + SIMPLE,
    ],
)
def test_abstains_without_repeatable_guarded_set_growth(source):
    assert detect_typescript_loops([("fixture.ts", source.encode())], warnings=[]) == []


def test_parser_warnings_and_stable_order():
    warnings = []
    files = [("b.tsx", SIMPLE.encode()), ("broken.ts", b"function {"), ("a.ts", BRANCHED.encode())]
    records = detect_typescript_loops(files, warnings=warnings)
    assert [obj["id"] for obj in records] == ["L001", "L002"]
    assert [obj["evidence"][0]["span"]["path"] for obj in records] == ["a.ts", "b.tsx"]
    assert [warning["path"] for warning in warnings] == ["broken.ts"]
    assert records == detect_typescript_loops(reversed(files), warnings=[])


@pytest.mark.parametrize(
    "source",
    [
        SIMPLE.replace("if (seen.size", "if (!seen.has(item)) continue; if (seen.size"),
        SIMPLE.replace("if (seen.size", "if (seen.size < 2) continue; if (seen.size"),
        SIMPLE.replace("new Set<number>()", "new Set<number>(items)"),
        SIMPLE.replace("if (seen.size", "if (bypass || true) return; if (seen.size"),
    ],
)
def test_guarded_add_cannot_grow_or_is_unreachable(source):
    assert detect_typescript_loops([("fixture.ts", source.encode())], warnings=[]) == []
