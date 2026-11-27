"""Resolve and preview exactly the Git citations a configured endpoint would receive."""

from pathlib import Path

from core.llm.assessment import evidence_package
from core.llm.gateway import digest
from core.references import citation_errors, line_count
from orchestration.models import check_config
from orchestration.run_store import Document, RunStore, RunStoreError
from orchestration.scan import cited_blobs


def source_context(
    repo: Path, config: Document | None, report: Document
) -> tuple[dict[str, bytes], dict[str, int]]:
    paths = {
        record["span"]["path"]
        for loop in report["loops"]
        for owner in [loop, *loop["links"], *loop.get("delays", [])]
        for record in owner.get("evidence", [])
        if "span" in record
    }
    paths.update(
        span["path"]
        for loop in report["loops"]
        for element in loop["elements"]
        for span in element.get("spans", [])
    )
    if config:
        paths.update(
            item["span"]["path"]
            for item in config.get("context", [])
            if item["commit"] == report["repo"]["commit"]
        )
    blobs = cited_blobs(repo, report["repo"]["commit"], paths)
    return blobs, {path: line_count(blob) for path, blob in blobs.items()}


def extra_context(
    config: Document | None, loop: Document, commit: str, lines: dict[str, int]
) -> list[Document]:
    records = [
        {
            "kind": item["kind"],
            "span": item["span"],
            "commit": commit,
            "note": "Additional review context.",
        }
        for item in (config or {}).get("context", [])
        if item["commit"] == commit and item["loop_id"] == loop["id"]
    ]
    if citation_errors({**loop, "evidence": records}, commit, lines):
        raise RunStoreError(
            "E_SCHEMA_INVALID",
            "Review context has an unresolved coordinate.",
            30,
            retryable=False,
        )
    return records


def preview_scope(store: RunStore, run_id: str, repo: Path, config: Document | None) -> Document:
    if config is not None:
        check_config(config)
    kind = "candidates" if "candidates" in store.manifest(run_id)["artifacts"] else "loops"
    report = store.artifact(run_id, kind)
    commit = report["repo"]["commit"]
    if report["producer"]["name"] != "sysanalyze-static-rules":
        raise RunStoreError(
            "E_SCHEMA_INVALID", "Scope preview requires static candidates.", 30, retryable=False
        )
    blobs, lines = source_context(repo, config, report)
    packages = []
    for loop in report["loops"]:
        if citation_errors(loop, commit, lines):
            raise RunStoreError(
                "E_SCHEMA_INVALID", "Unresolved candidate citation.", 30, retryable=False
            )
        try:
            data, refs = evidence_package(
                loop, blobs, commit, extra_context(config, loop, commit, lines)
            )
        except UnicodeDecodeError as exc:
            raise RunStoreError(
                "E_SCHEMA_INVALID", "Unsupported citation encoding.", 30, retryable=False
            ) from exc
        packages.append(
            {
                "loop_id": loop["id"],
                "evidence_hash": digest([commit, data["evidence"]]),
                "sources": [
                    {"id": key, "kind": record["kind"], "span": record["span"]}
                    for key, record in refs.items()
                ],
            }
        )
    return {"run_id": run_id, "commit": commit, "packages": packages}
