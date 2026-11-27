import json
from pathlib import Path

import pytest

from core.loop_candidates import detect_loops
from core.validation import ContractValidator

RETRY = b"""import time

def fetch(limit):
    failures = 0
    while failures < limit:
        try:
            return request()
        except TimeoutError:
            failures += 1
            time.sleep(2 ** failures)
    raise TimeoutError
"""
RATE = b"""import time

class Bucket:
    def allow(self):
        now = time.monotonic()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now
        if self.tokens < 1:
            return False
        self.tokens -= 1
        return True
"""
CACHE = b"""class Service:
    def get(self, key):
        if key not in self.slots:
            self.slots[key] = load(key)
        return self.slots[key]
"""


def test_candidates_valid_and_source_backed() -> None:
    blobs = {"retry.py": RETRY, "bucket.py": RATE, "cache.py": CACHE}
    result = detect_loops(blobs.items())
    assert result == detect_loops(reversed(list(blobs.items())))
    assert [
        (loop["id"], loop["pattern"], loop["status"], loop["confidence"]) for loop in result
    ] == [
        ("L001", "rate-limit", "candidate", "low"),
        ("L002", "cache", "candidate", "low"),
        ("L003", "retry-backoff", "candidate", "low"),
    ]
    envelope = json.loads(
        (Path(__file__).resolve().parents[1] / "examples/loops.example.json").read_text()
    )
    envelope.pop("archetypes")
    envelope["loops"] = result
    assert ContractValidator.bundled().validate("loops", envelope) == []
    proof_lines = [
        [[5, 6, 8, 9], [10, 11]],
        [[3, 5], [4, 4]],
        [[5, 7], [8, 9]],
    ]
    for loop, expected in zip(result, proof_lines, strict=True):
        for link, lines in zip(loop["links"], expected, strict=True):
            spans = [e["span"] for e in link["evidence"]]
            assert [s["start_line"] for s in spans] == lines
            for span in spans:
                assert (
                    1
                    <= span["start_line"]
                    <= span["end_line"]
                    <= len(blobs[span["path"]].splitlines())
                )
    assert result[2]["delays"][0]["evidence"][0]["span"]["start_line"] == 10


@pytest.mark.parametrize(
    "blob",
    [
        RETRY.replace(b"failures += 1", b"log(failures)"),
        RETRY.replace(b"2 ** failures", b"2 ** other"),
        RETRY.replace(b"time.sleep", b"logger.info"),
        RETRY.replace(b"failures < limit", b"observed < limit"),
        RETRY.replace(b"import time", b"import time\ntime = fake"),
        RATE.replace(b"self.tokens -= 1", b"self.other -= 1"),
        RATE.replace(b"return False", b"report(self.tokens)"),
        RATE.replace(b"self.updated = now", b"self.observed = now"),
        RATE.replace(b"self.rate)", b"self.capacity)"),
        RATE.replace(b"import time", b"import time\nmin = other"),
        CACHE.replace(b"self.slots[key] = load(key)", b"report(key)"),
        CACHE.replace(b"self.slots[key] = load(key)", b"self.slots[other] = load(key)"),
        CACHE.replace(b"self.slots[key] = load(key)", b"self.somewhere[key] = load(key)"),
        CACHE.replace(b"not in", b"in"),
        CACHE.replace(b"load(key)", b"load(other)"),
        b"# retry-backoff rate-limit cache",
        b"def broken(\n",
    ],
)
def test_no_candidate_without_feedback_evidence(blob: bytes) -> None:
    assert detect_loops([("x.py", blob)]) == []


def test_parse_failure_returns_bounded_coverage_diagnostic() -> None:
    warnings = []
    blob = b"def bad(secret_key=\n"
    assert detect_loops([("z.py", blob), ("a.py", b"\xff")], warnings=warnings) == []
    assert warnings == [
        {"path": "a.py", "reason": "Python syntax or encoding could not be parsed"},
        {"path": "z.py", "reason": "Python syntax or encoding could not be parsed"},
    ]
    assert "secret_key" not in str(warnings)
