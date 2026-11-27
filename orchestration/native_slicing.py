"""Batch trusted native syntax readers; repository paths never reach a toolchain."""

import base64
import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestration.run_store import Document, RunStoreError

_PARSERS = Path(__file__).resolve().parent / "parsers"


def _missing(language: str) -> RunStoreError:
    hint = (
        "Install Go and add go to PATH."
        if language == "go"
        else "Install a full JDK (11 or newer) and add java and javac to PATH."
    )
    return RunStoreError("E_TOOL_MISSING", hint, 40, retryable=True)


def _unpack(field: bytes) -> str:
    return base64.b64decode(field, validate=True).decode("utf-8")


def _groups(language: str, output: bytes) -> Iterator[list[Document]]:
    rows: list[Document] = []
    for line in output.splitlines():
        if language == "go":
            group = json.loads(line)
            if not isinstance(group, list) or not all(isinstance(row, dict) for row in group):
                raise ValueError("Expected a native symbol array.")
            yield group
        elif not line:
            yield rows
            rows = []
        else:
            name, first, last, syntax, text, names, version = line.split(b"\t")
            rows.append(
                {
                    "Name": _unpack(name),
                    "First": int(first),
                    "Last": int(last),
                    "Syntax": _unpack(syntax),
                    "Text": _unpack(text),
                    "Names": _unpack(names).splitlines(),
                    "Version": version.decode(),
                }
            )
    if rows:
        raise ValueError("Unterminated native symbol array.")


def native_batch(language: str, sources: dict[str, bytes]) -> dict[str, list[Document]]:
    """Read one language's pinned blobs in order, including files with no declarations."""
    if language not in ("go", "java"):
        raise ValueError("Expected go or java.")
    if not sources:
        return {}
    exe = shutil.which(language)
    if not exe or (language == "java" and not shutil.which("javac")):
        raise _missing(language)
    args = (
        [exe, "run", str(_PARSERS / "slice.go")]
        if language == "go"
        else [exe, str(_PARSERS / "Slice.java")]
    )
    try:
        # Frames contain only a nonnegative big-endian int32 length and the exact bytes.
        frames = b"".join(
            part for blob in sources.values() for part in (len(blob).to_bytes(4, signed=True), blob)
        )
        with TemporaryDirectory() as tmp:
            env = {
                "PATH": os.environ.get("PATH", os.defpath),
                "HOME": tmp,
                "GOCACHE": str(Path(tmp) / "cache"),
                "GOPROXY": "off",
                "GOWORK": "off",
                "GOENV": "off",
                "GOTOOLCHAIN": "local",
                "GO111MODULE": "off",
            }
            result = subprocess.run(
                args, cwd=tmp, env=env, input=frames, capture_output=True, timeout=90, check=True
            )
        return dict(zip(sources, _groups(language, result.stdout), strict=True))
    except FileNotFoundError:
        raise _missing(language) from None
    except (subprocess.SubprocessError, OSError, ValueError, OverflowError) as exc:
        if isinstance(exc, subprocess.CalledProcessError) and language == "java":
            # A macOS launcher stub exists on PATH even on hosts without a JDK.
            if exc.returncode == 40 or b"Unable to locate a Java Runtime" in (exc.stderr or b""):
                raise _missing(language) from None
        raise RunStoreError(
            "E_TOOL_FAILED",
            f"{language} could not parse the committed source.",
            20,
            retryable=False,
        ) from None
