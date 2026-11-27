"""Score the same adjudicated cases before and after review and compare model subsets."""

import argparse
import itertools
import json
from collections import Counter
from pathlib import Path

from core.references import citation_errors, line_count
from core.validation import ContractValidator
from orchestration.run_store import Document, RunStore, RunStoreError
from orchestration.scan import ScanError, cited_blobs


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def metrics(positive: set[str], predictions: set[str]) -> Document:
    hits = len(positive & predictions)
    return {
        "tp": hits,
        "fp": len(predictions - positive),
        "fn": len(positive - predictions),
        "precision": _ratio(hits, len(predictions)),
        "recall": _ratio(hits, len(positive)),
    }


def evaluate(store: RunStore, run_id: str, gold: Document, repo: Path) -> Document:
    contracts = ContractValidator.bundled()
    candidates = store.artifact(run_id, "candidates")["loops"]
    verified = store.artifact(run_id, "verified")["loops"]
    review = store.artifact(run_id, "verification")
    if contracts.validate("loop_gold", gold) or gold["commit"] != review["commit"]:
        raise ValueError("Expected validated gold for the run commit.")
    truth = {case["id"] for case in gold["cases"] if case["positive"]}
    locations = [c["span"]["path"] for c in gold["cases"]]
    locations += [
        r["span"]["path"]
        for loop in verified
        for owner in [loop, *loop["links"], *loop.get("delays", [])]
        for r in owner.get("evidence", [])
        if "span" in r
    ]
    locations += [
        s["path"] for loop in verified for e in loop["elements"] for s in e.get("spans", [])
    ]
    for record in review["rounds"]:
        locations += [e["span"]["path"] for e in record["evidence"]]
    blobs = cited_blobs(repo, review["commit"], set(locations))
    sizes = {path: line_count(blob) for path, blob in blobs.items()}

    def exists(span: Document) -> bool:
        return 1 <= span["start_line"] <= span["end_line"] <= sizes.get(span["path"], 0)

    if any(not exists(case["span"]) for case in gold["cases"]):
        raise ValueError("Unresolved gold citation.")
    ids = {}
    unmatched = []
    for loop in candidates:
        spans = [record["span"] for record in loop.get("evidence", []) if "span" in record]
        hits = [
            case["id"]
            for case in gold["cases"]
            if case["pattern"] == loop["pattern"]
            and any(
                s["path"] == case["span"]["path"]
                and s["start_line"]
                <= case["span"]["start_line"]
                <= case["span"]["end_line"]
                <= s["end_line"]
                for s in spans
            )
        ]
        if len(hits) > 1 or (hits and hits[0] in ids.values()):
            raise ValueError("Ambiguous gold match.")
        if hits:
            ids[loop["id"]] = hits[0]
        else:
            unmatched.append(loop["id"])

    accepted = [loop for loop in verified if loop["status"] == "verified"]
    checks = sum(
        bool(loop.get("evidence")) and not citation_errors(loop, review["commit"], sizes)
        for loop in accepted
    )
    last = {row["loop_id"]: row for row in review["rounds"]}
    models = [
        (op["family"], op["model"], op["endpoint_hash"])
        for row in list(last.values())[:1]
        for op in row["opinions"]
    ]
    combinations = []
    for count in (1, 2, 4):
        for subset in itertools.combinations(models, count):
            predictions = set()
            covered = abstained = disagree = 0
            for lid, row in last.items():
                if lid not in ids:
                    continue
                opinions = [
                    op
                    for op in row["opinions"]
                    if (op["family"], op["model"], op["endpoint_hash"]) in subset
                ]
                if len(opinions) != count or any(op["status"] != "ok" for op in opinions):
                    continue
                covered += 1
                verdicts = {op["verdict"] for op in opinions}
                if len(verdicts) > 1:
                    disagree += 1
                if verdicts == {"pass"}:
                    predictions.add(ids[lid])
                elif verdicts != {"fail"}:
                    abstained += 1
            selected_calls = [
                call
                for call in review["calls"]
                if call["prompt"].startswith("verifier-")
                and (call["family"], call["model"], call["endpoint_hash"]) in subset
            ]
            combinations.append(
                {
                    "models": [{"family": f, "model": m, "endpoint_hash": h} for f, m, h in subset],
                    "verifier_calls": len(selected_calls),
                    "known_tokens": sum(c["total_tokens"] or 0 for c in selected_calls),
                    "calls_missing_usage": sum(c["total_tokens"] is None for c in selected_calls),
                    "known_call_ms": sum(c["elapsed_ms"] or 0 for c in selected_calls),
                    "calls_missing_latency": sum(c["elapsed_ms"] is None for c in selected_calls),
                    "covered": covered,
                    "coverage": _ratio(covered, len(gold["cases"])),
                    "disagreed": disagree,
                    "abstained": abstained,
                    **metrics(truth, predictions),
                }
            )
    calls = review["calls"]
    citations = [e["span"] for row in review["rounds"] for e in row["evidence"]]
    return {
        "commit": review["commit"],
        "split": gold["split"],
        "review_ref": gold["review_ref"],
        "cases": len(gold["cases"]),
        "unadjudicated_candidates": unmatched,
        "before": metrics(truth, set(ids.values())),
        "after": metrics(truth, {ids[loop["id"]] for loop in accepted if loop["id"] in ids}),
        "verified": len(accepted),
        "verified_with_valid_evidence": checks,
        "verified_coverage": _ratio(checks, len(accepted)),
        "cited_spans": len(citations),
        "valid_spans": sum(map(exists, citations)),
        "opinion_status_totals": dict(
            Counter(op["status"] for row in review["rounds"] for op in row["opinions"])
        ),
        "combinations": combinations,
        "calls": len(calls),
        "known_tokens": sum(c["total_tokens"] or 0 for c in calls),
        "calls_missing_usage": sum(c["total_tokens"] is None for c in calls),
        "mode": review["mode"],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("run_id")
    parser.add_argument("gold", type=Path)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    args = parser.parse_args()
    try:
        target = args.gold.resolve(strict=True)
        if not target.is_relative_to(args.gold.parent.resolve(strict=True)) or not target.is_file():
            raise ValueError("Invalid gold file.")
        result = evaluate(
            RunStore(args.runs_dir), args.run_id, json.loads(target.read_text()), args.repo
        )
    except (ValueError, OSError, RunStoreError, ScanError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 30
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
