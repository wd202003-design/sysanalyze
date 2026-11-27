"""Conservative source-backed Python loop candidates for review, version 1.0."""

import ast
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from core.source_index import parse_python_source, python_name_bindings

Function = ast.FunctionDef | ast.AsyncFunctionDef
Located = ast.stmt | ast.expr | ast.ExceptHandler


@dataclass(frozen=True)
class _Candidate:
    pattern: str
    stock: str
    action: str
    guard_effect: str
    action_effect: str
    guard_sign: str
    decision: tuple[Located, ...]
    change: tuple[Located, ...]
    delay: ast.Call | None = None


def _name(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


def _int(node: ast.AST, value: int) -> bool:
    return isinstance(node, ast.Constant) and type(node.value) is int and node.value == value


def _time_call(node: ast.AST, method: str) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and _name(node.func.value, "time")
        and node.func.attr == method
        and not node.keywords
    )


def _member(node: ast.AST, receiver: str) -> str | None:
    if isinstance(node, ast.Attribute) and _name(node.value, receiver):
        return node.attr
    return None


def _cache(body: list[ast.stmt], receiver: str) -> _Candidate | None:
    match body:
        case [
            ast.If(
                test=ast.Compare(
                    left=ast.Name(id=key), ops=[ast.NotIn()], comparators=[table]
                ) as guard,
                body=[ast.Assign(targets=[ast.Subscript() as write], value=ast.Call() as load)],
                orelse=[],
            ),
            ast.Return(value=ast.Subscript() as read),
        ]:
            pass
        case _:
            return None
    cache = _member(table, receiver)
    if (
        cache is None
        or _member(write.value, receiver) != cache
        or _member(read.value, receiver) != cache
        or not _name(write.slice, key)
        or not _name(read.slice, key)
        or len(load.args) != 1
        or not _name(load.args[0], key)
        or load.keywords
    ):
        return None
    return _Candidate(
        "cache",
        "Cached presence of the requested key",
        "Load and store on miss",
        "Presence of the key inhibits the miss branch; the function returns the same slot.",
        "The miss branch writes the loader result into the slot tested for membership.",
        "-",
        (guard, read),
        (write, load),
    )


def _retry(body: list[ast.stmt]) -> _Candidate | None:
    match body:
        case [
            ast.Assign(targets=[ast.Name(id=counter)], value=initial),
            ast.While(
                test=ast.Compare(left=left, ops=[ast.Lt()], comparators=[limit]) as guard,
                body=[
                    ast.Try(
                        body=[ast.Return(value=ast.Call() as request)],
                        handlers=[handler],
                        orelse=[],
                        finalbody=[],
                    )
                ],
                orelse=[],
            ),
            *after,
        ]:
            pass
        case _:
            return None
    if not _int(initial, 0) or not _name(left, counter):
        return None
    if not (
        isinstance(limit, ast.Name)
        and limit.id != counter
        or isinstance(limit, ast.Constant)
        and type(limit.value) is int
        and limit.value > 1
    ):
        return None
    if after and not (len(after) == 1 and isinstance(after[0], (ast.Return, ast.Raise))):
        return None
    match handler:
        case ast.ExceptHandler(
            type=ast.Name(),
            name=None,
            body=[
                ast.AugAssign(target=target, op=ast.Add(), value=one) as increment,
                ast.Expr(
                    value=ast.Call(
                        args=[
                            ast.BinOp(left=ast.Constant(value=base), op=ast.Pow(), right=exponent)
                        ]
                    ) as sleep
                ),
            ],
        ):
            pass
        case _:
            return None
    if (
        not _name(target, counter)
        or not _int(one, 1)
        or not _time_call(sleep, "sleep")
        or not isinstance(base, (int, float))
        or base <= 1
        or not _name(exponent, counter)
    ):
        return None
    return _Candidate(
        "retry-backoff",
        "Count of caught failures",
        "Attempts admitted below the failure limit",
        "A higher counter leaves fewer attempts below the less-than guard.",
        "An exception from the attempted call increments the counter used by the next guard.",
        "-",
        (guard, request),
        (handler, increment),
        sleep,
    )


def _rate_limit(body: list[ast.stmt], receiver: str) -> _Candidate | None:
    match body:
        case [
            ast.Assign(targets=[ast.Name(id=now)], value=ast.Call(args=[]) as clock),
            ast.Assign(
                targets=[stock],
                value=ast.Call(
                    func=ast.Name(id="min"),
                    keywords=[],
                    args=[
                        cap,
                        ast.BinOp(
                            left=previous,
                            op=ast.Add(),
                            right=ast.BinOp(
                                left=ast.BinOp(left=sample, op=ast.Sub(), right=last),
                                op=ast.Mult(),
                                right=rate,
                            ),
                        ),
                    ],
                ),
            ) as refill,
            ast.Assign(targets=[update], value=stamp),
            ast.If(
                test=ast.Compare(left=balance, ops=[ast.Lt()], comparators=[cost]) as guard,
                body=[ast.Return(value=ast.Constant(value=False)) as deny],
                orelse=[],
            ),
            ast.AugAssign(target=consume, op=ast.Sub(), value=debit) as subtraction,
            ast.Return(value=ast.Constant(value=True)) as allow,
        ]:
            pass
        case _:
            return None
    bucket = _member(stock, receiver)
    timestamp = _member(last, receiver)
    fields = {bucket, timestamp, _member(cap, receiver), _member(rate, receiver)}
    if (
        not _time_call(clock, "monotonic")
        or None in fields
        or len(fields) != 4
        or not _name(sample, now)
        or not _name(stamp, now)
        or _member(update, receiver) != timestamp
        or any(_member(member, receiver) != bucket for member in (previous, balance, consume))
        or not _int(cost, 1)
        or not _int(debit, 1)
    ):
        return None
    return _Candidate(
        "rate-limit",
        "Remaining admission tokens",
        "Requests admitted by the token bucket",
        "After the elapsed-time refill, a balance below one token rejects the request.",
        "Each admitted request subtracts one from the balance read at the next invocation.",
        "+",
        (clock, refill, guard, deny),
        (subtraction, allow),
    )


def _time_imported(tree: ast.Module) -> bool:
    imports = [
        a for statement in tree.body if isinstance(statement, ast.Import) for a in statement.names
    ]
    return any(a.name == "time" and a.asname is None for a in imports)


def _record(number: int, path: str, fn: Function, candidate: _Candidate) -> dict[str, Any]:
    def evidence(node: Located, reason: str) -> dict[str, Any]:
        return {
            "kind": "code",
            "note": reason,
            "span": {
                "path": path,
                "start_line": node.lineno,
                "end_line": node.end_lineno or node.lineno,
                "symbol": fn.name,
            },
        }

    links = [
        {
            "id": "K1",
            "from": "E1",
            "to": "E2",
            "polarity": candidate.guard_sign,
            "kind": "control",
            "mechanism": candidate.guard_effect,
            "evidence": [evidence(node, candidate.guard_effect) for node in candidate.decision],
        },
        {
            "id": "K2",
            "from": "E2",
            "to": "E1",
            "polarity": "-" if candidate.guard_sign == "+" else "+",
            "kind": "data",
            "mechanism": candidate.action_effect,
            "evidence": [evidence(node, candidate.action_effect) for node in candidate.change],
        },
    ]
    result: dict[str, Any] = {
        "id": f"L{number:03d}",
        "name": f"{candidate.pattern} in {fn.name}",
        "type": "B",
        "status": "candidate",
        "pattern": candidate.pattern,
        "confidence": "low",
        "elements": [
            {"id": "E1", "role": "stock", "name": candidate.stock},
            {"id": "E2", "role": "actuator", "name": candidate.action},
        ],
        "links": links,
        "evidence": [evidence(fn, "Function containing the guard and the state change.")],
    }
    if candidate.delay:
        result["delays"] = [
            {
                "kind": "backoff",
                "link_id": "K1",
                "evidence": [
                    evidence(
                        candidate.delay,
                        "The exception handler sleeps for a power of the failure count.",
                    )
                ],
            }
        ]
    return result


def detect_loops(
    sources: Iterable[tuple[str, bytes]], *, warnings: list[dict[str, str]] | None = None
) -> list[dict[str, Any]]:
    """Detect three explicit method-body shapes; callers pin inputs and validate the envelope."""
    found: list[tuple[str, Function, _Candidate]] = []
    unparsed: set[str] = set()
    for path, blob in sources:
        if PurePosixPath(path).suffix.lower() != ".py":
            continue
        try:
            tree = parse_python_source(path, blob)
        except (SyntaxError, ValueError, UnicodeError, RecursionError):
            unparsed.add(path)
            continue
        bindings = python_name_bindings(tree)
        timed = _time_imported(tree) and bindings["time"] == 1 and "*" not in bindings
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
            args = [*fn.args.posonlyargs, *fn.args.args]
            receiver = args[0].arg if args else ""
            match = _cache(body, receiver)
            if match is None and timed:
                match = _retry(body)
                if match is None and "min" not in bindings:
                    match = _rate_limit(body, receiver)
            if match is not None:
                found.append((path, fn, match))
    if warnings is not None:
        warnings.extend(
            {"path": path, "reason": "Python syntax or encoding could not be parsed"}
            for path in sorted(unparsed)
        )
    return [
        _record(i, path, fn, candidate)
        for i, (path, fn, candidate) in enumerate(
            sorted(found, key=lambda found: (found[0], found[1].lineno)), 1
        )
    ]
