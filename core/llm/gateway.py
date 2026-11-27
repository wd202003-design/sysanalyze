"""Provider wire formats, content-addressed replay and bounded structured inference."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator

type Document = dict[str, Any]


class ModelError(Exception):
    def __init__(self, code: str, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def digest(value: object) -> str:
    raw = json.dumps(
        value, ensure_ascii=True, separators=(",", ":"), sort_keys=True, allow_nan=False
    )
    return hashlib.sha256(raw.encode()).hexdigest()


@dataclass(frozen=True)
class Endpoint:
    family: str
    model: str
    url: str
    output_tokens: int


def wire_request(endpoint: Endpoint, prompt: str, data: Document) -> Document:
    content = json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    if endpoint.family == "gemini":
        return {
            "systemInstruction": {"parts": [{"text": prompt}]},
            "contents": [{"role": "user", "parts": [{"text": content}]}],
            "generationConfig": {
                "maxOutputTokens": endpoint.output_tokens,
                "responseMimeType": "application/json",
            },
        }
    if endpoint.family == "gpt":
        return {
            "model": endpoint.model,
            "instructions": prompt,
            "input": content,
            "text": {"format": {"type": "json_object"}},
            "store": False,
            "max_output_tokens": endpoint.output_tokens,
        }
    if endpoint.family not in {"qwen", "deepseek", "local"}:
        raise ModelError("E_SCHEMA_INVALID", "Unknown model family.", retryable=False)
    return {
        "model": endpoint.model,
        "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": content}],
        "response_format": {"type": "json_object"},
        "max_tokens": endpoint.output_tokens,
    }


def response_text(family: str, response: Document) -> str:
    if family == "gemini":
        candidate = response["candidates"][0]
        if candidate["finishReason"] != "STOP":
            raise ValueError("incomplete generation")
        parts = candidate["content"]["parts"]
        values = [part["text"] for part in parts if not part.get("thought")]
    elif family == "gpt":
        if response["status"] != "completed":
            raise ValueError("incomplete generation")
        values = [
            part["text"]
            for item in response["output"]
            if item["type"] == "message"
            for part in item["content"]
            if part["type"] == "output_text"
        ]
    else:
        choice = response["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ValueError("incomplete generation")
        values = [choice["message"]["content"]]
    if len(values) != 1 or not isinstance(values[0], str):
        raise ValueError("expected one text response")
    return values[0]


def infer(
    endpoint: Endpoint,
    version: str,
    prompt: str,
    data: Document,
    schema: Document,
    valid: Callable[[Document], bool],
    *,
    lookup: Callable[[str], Document | None],
    save: Callable[[str, Document], None],
    request: Callable[[str, Document], Document],
    attempts: int = 2,
) -> Document:
    body = wire_request(endpoint, prompt, data)
    key = digest([endpoint.family, endpoint.model, endpoint.url, version, body, schema])
    validator = Draft202012Validator(schema)
    cached = lookup(key)
    if cached is not None:
        if not validator.is_valid(cached) or not valid(cached):
            raise ModelError(
                "E_LLM_OUTPUT_INVALID", "Invalid cached model output.", retryable=False
            )
        return cached

    def unique_fields(pairs: list[tuple[str, Any]]) -> Document:
        result: Document = {}
        for name, value in pairs:
            if name in result:
                raise ValueError("Duplicate model response field.")
            result[name] = value
        return result

    for _ in range(attempts):
        try:
            reply = request(key, body)
        except ModelError as exc:
            if exc.code != "E_LLM_OUTPUT_INVALID":
                raise
            continue
        try:
            value = json.loads(
                response_text(endpoint.family, reply), object_pairs_hook=unique_fields
            )
            if isinstance(value, dict) and validator.is_valid(value) and valid(value):
                save(key, value)
                return value
        except (ValueError, KeyError, IndexError, TypeError, RecursionError):
            continue
    raise ModelError("E_LLM_OUTPUT_INVALID", "Invalid structured model output.", retryable=False)
