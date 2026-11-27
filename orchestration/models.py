"""Own endpoint permissions, replay, retry accounting and a run-local validated output cache."""

import http.client
import json
import os
import sqlite3
from collections.abc import Callable
from importlib.resources import files
from time import monotonic
from urllib.parse import urlsplit

from core.llm.assessment import coherent_verdict, response_schema
from core.llm.gateway import Document, Endpoint, ModelError, digest, infer
from core.sensitive import sensitive_text

VERSIONS = {"modeler": "1.0", "verifier": "1.0"}


def check_config(config: Document) -> None:
    from core.validation import ContractValidator

    if ContractValidator.bundled().validate("model_config", config):
        raise ModelError("E_SCHEMA_INVALID", "Invalid model configuration.", retryable=False)
    identities = [(p["url"], p["model"]) for p in config["participants"]]
    if len(set(identities)) != len(identities):
        raise ModelError("E_SCHEMA_INVALID", "Duplicate model deployment.", retryable=False)
    for participant in config["participants"]:
        try:
            url = urlsplit(participant["url"])
            port = url.port
        except ValueError as exc:
            raise ModelError(
                "E_SCHEMA_INVALID", "Invalid model endpoint.", retryable=False
            ) from exc
        local = url.hostname in {"localhost", "127.0.0.1", "::1"} and url.scheme == "http"
        if (
            not url.hostname
            or port == 0
            or any(ord(c) < 33 or ord(c) > 126 for c in participant["url"])
            or url.username
            or url.password
            or url.query
            or url.fragment
            or not (url.scheme == "https" or local)
        ):
            raise ModelError(
                "E_SCHEMA_INVALID", "Expected a credential-free endpoint URL.", retryable=False
            )


def _post(participant: Document, body: Document) -> Document:
    url = urlsplit(participant["url"])
    connection_class = (
        http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    )
    connection = connection_class(url.hostname or "", url.port, timeout=30)
    headers = {"Content-Type": "application/json"}
    if "token_env" in participant:
        token = os.environ.get(participant["token_env"])
        if not token:
            raise ModelError("E_TOOL_MISSING", "Model credential is unavailable.", retryable=False)
        if participant["family"] == "gemini":
            headers["x-goog-api-key"] = token
        else:
            headers["Authorization"] = "Bearer " + token
    try:
        connection.request("POST", url.path or "/", json.dumps(body).encode(), headers)
        response = connection.getresponse()
        if response.status != 200:
            raise ModelError(
                "E_TOOL_FAILED",
                "Endpoint request failed.",
                retryable=response.status in {429, 502, 503, 504},
            )
        raw = response.read(2**20 + 1)
        if len(raw) > 2**20:
            raise ValueError("response too large")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("expected response object")
        return result
    except TimeoutError as exc:
        raise ModelError("E_TOOL_FAILED", "Endpoint timed out.", retryable=True) from exc
    except (OSError, http.client.HTTPException) as exc:
        raise ModelError("E_TOOL_FAILED", "Endpoint unavailable.", retryable=True) from exc
    except (ValueError, RecursionError) as exc:
        raise ModelError(
            "E_LLM_OUTPUT_INVALID", "Malformed endpoint response.", retryable=False
        ) from exc
    finally:
        connection.close()


class Gateway:
    def __init__(self, config: Document, db: sqlite3.Connection) -> None:
        check_config(config)
        self.config = config
        self.db = db
        db.execute(
            "CREATE TABLE IF NOT EXISTS model_cache (key TEXT PRIMARY KEY, output TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS model_calls (key TEXT NOT NULL, reserved INTEGER NOT NULL, used INTEGER, record TEXT NOT NULL)"
        )
        db.commit()

    def call(
        self, task: str, participant: Document, data: Document, loop: Document, refs: Document
    ) -> Document:
        endpoint = Endpoint(
            participant["family"],
            participant["model"],
            participant["url"],
            self.config["output_tokens"],
        )
        version = {"knowledge": "1.0", "knowledge_verifier": "1.0", **VERSIONS}[task]
        prompt = (
            files("core.llm")
            .joinpath("prompts", f"{task}-{version}.txt")
            .read_text(encoding="utf-8")
        )
        if task in {"knowledge", "knowledge_verifier"} and sensitive_text(
            json.dumps(data, ensure_ascii=False)
        ):
            raise ModelError(
                "E_REPO_UNSUPPORTED", "Knowledge input contains sensitive text.", retryable=False
            )
        if any(
            sensitive_text(entry["text"]) or sensitive_text(str(entry.get("span", {})))
            for entry in data["evidence"]
        ):
            raise ModelError(
                "E_REPO_UNSUPPORTED", "Evidence package contains sensitive text.", retryable=False
            )
        input_hash = digest(data)
        evidence_hash = digest([data["commit"], data["evidence"]])
        if self.config["mode"] == "live" and (
            data["commit"] not in participant["allowed_commits"]
            or evidence_hash not in participant["approved_inputs"]
        ):
            raise ModelError(
                "E_REPO_UNSUPPORTED",
                f"Evidence package requires approval ({evidence_hash}).",
                retryable=False,
            )

        def lookup(key: str) -> Document | None:
            row = self.db.execute("SELECT output FROM model_cache WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None

        def save(key: str, output: Document) -> None:
            with self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO model_cache VALUES (?,?)", (key, json.dumps(output))
                )

        def request(key: str, body: Document) -> Document:
            replies = self.config.get("responses", {})
            if self.config["mode"] == "replay" and key not in replies:
                raise ModelError(
                    "E_TOOL_MISSING", f"Missing recorded {task} response ({key}).", retryable=False
                )
            # Commit the reservation before delivery so process death cannot reset the shared budget.
            reserved = (
                len(json.dumps(body, ensure_ascii=True).encode()) + 128 + endpoint.output_tokens
            )
            audit = {
                "family": endpoint.family,
                "model": endpoint.model,
                "endpoint_hash": digest(endpoint.url),
                "input_hash": input_hash,
                "prompt": f"{task}-{version}",
                "sources": [e["span"] for e in data["evidence"]],
                "reserved_tokens": reserved,
                "total_tokens": None,
                "output_limit": endpoint.output_tokens,
                "elapsed_ms": None,
            }
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                calls, charged = self.db.execute(
                    "SELECT COUNT(*), COALESCE(SUM(COALESCE(used,reserved)),0) FROM model_calls"
                ).fetchone()
                if (
                    calls >= self.config["max_calls"]
                    or charged + reserved > self.config["token_budget"]
                ):
                    raise ModelError(
                        "E_BUDGET_EXCEEDED", "Run model budget exhausted.", retryable=False
                    )
                row = self.db.execute(
                    "INSERT INTO model_calls VALUES (?,?,NULL,?)",
                    (key, reserved, json.dumps(audit)),
                ).lastrowid
            start = monotonic()
            reply = replies[key] if self.config["mode"] == "replay" else _post(participant, body)
            usage = (
                reply.get("usageMetadata", {})
                if endpoint.family == "gemini"
                else reply.get("usage", {})
            )
            tokens = (
                usage.get("totalTokenCount" if endpoint.family == "gemini" else "total_tokens")
                if isinstance(usage, dict)
                else None
            )
            if type(tokens) is not int or tokens < 0:
                tokens = None
            audit.update(total_tokens=tokens, elapsed_ms=int((monotonic() - start) * 1000))
            with self.db:
                self.db.execute(
                    "UPDATE model_calls SET used=?, record=? WHERE rowid=?",
                    (tokens, json.dumps(audit), row),
                )
            if tokens is not None and charged + tokens > self.config["token_budget"]:
                raise ModelError(
                    "E_BUDGET_EXCEEDED",
                    "Endpoint reported usage above the run token budget.",
                    retryable=False,
                )
            return reply

        valid: Callable[[Document], bool] = (
            coherent_verdict if task == "verifier" else lambda _: True
        )
        return infer(
            endpoint,
            f"{task}-{version}",
            prompt,
            data,
            response_schema(task, loop, list(refs)),
            valid,
            lookup=lookup,
            save=save,
            request=request,
        )

    def calls(self) -> list[Document]:
        return [
            json.loads(row[0])
            for row in self.db.execute("SELECT record FROM model_calls ORDER BY rowid")
        ]

    def compare(self, data: Document, loop: Document, refs: Document, number: int) -> Document:
        opinions = []
        for participant in self.config["participants"]:
            start = monotonic()
            record = {k: participant[k] for k in ("family", "model")}
            record["endpoint_hash"] = digest(participant["url"])
            try:
                opinion = self.call("verifier", participant, data, loop, refs)
                record.update(status="ok", **opinion)
            except ModelError as exc:
                if len(self.config["participants"]) == 1:
                    raise
                status = {
                    "E_REPO_UNSUPPORTED": "denied",
                    "E_TOOL_MISSING": "missing",
                    "E_BUDGET_EXCEEDED": "budget",
                    "E_LLM_OUTPUT_INVALID": "invalid",
                }.get(exc.code, "failed")
                record["status"] = "timeout" if isinstance(exc.__cause__, TimeoutError) else status
            record["elapsed_ms"] = int((monotonic() - start) * 1000)
            opinions.append(record)
        valid = sum(op["status"] == "ok" for op in opinions)
        planned = len(opinions)
        comparison = "incomplete" if valid < 2 else "partial" if valid < planned else "complete"
        return {
            "loop_id": loop["id"],
            "round": number,
            "input_hash": digest(data),
            "evidence": [{"id": key, "span": value["span"]} for key, value in refs.items()],
            "opinions": opinions,
            "planned": planned,
            "valid": valid,
            "failed": planned - valid,
            "comparison": "single" if planned == valid == 1 else comparison,
        }
