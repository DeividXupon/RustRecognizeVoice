"""Measure provider and tool boundaries without retaining their inputs or outputs."""

from __future__ import annotations

import asyncio
import inspect
import re
import sqlite3
import time
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import aclosing, contextmanager
from functools import wraps
from typing import ParamSpec, TypeVar, cast
from uuid import uuid4

from xupon.storage import telemetry
from xupon.storage.context import ensure_turn
from xupon.storage.provider_details import (
    ProviderDetails,
    failure_response,
    routing_error_message,
)

P = ParamSpec("P")
R = TypeVar("R")
Part = str | dict[str, object]


def _label(value: object) -> str | None:
    """Keep bounded service identifiers and exception class names out of free-text logging."""
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_. -]{1,100}", value):
        return value
    return None


def _usage(owner: object) -> dict[str, int] | None:
    """Keep only token counts reported by providers that expose their usage metadata."""
    value = getattr(owner, "last_usage", None)
    if not isinstance(value, dict):
        return None
    return {
        key: amount
        for key, amount in value.items()
        if isinstance(key, str)
        and key.endswith("TokenCount")
        and type(amount) is int
        and amount >= 0
    }


@contextmanager
def provider_attempt(
    provider: str,
    capability: str,
    model: str | None = None,
    *,
    owner: object = None,
    operation: str | None = None,
) -> Iterator[ProviderDetails]:
    """Measure completion, cancellation or failure of one provider operation."""
    diagnostics: ProviderDetails = {"operation": operation} if operation else {}
    if telemetry.active() is None:
        yield diagnostics
        return
    at, started = time.time(), time.monotonic()
    worker_turn, tool_ident = telemetry.turn.get(), telemetry.tool.get()
    outcome, error = "done", None
    try:
        yield diagnostics
    except (asyncio.CancelledError, GeneratorExit):
        outcome = "cancelled"
        raise
    except BaseException as exc:
        error = _label(type(exc).__name__)
        outcome = (
            "cancelled"
            if error in ("Cancelled", "VoiceCancelled", "SpeakerCancelled")
            else "error"
        )
        if response := failure_response(exc):
            diagnostics["response"] = response
        if local_error := routing_error_message(exc):
            diagnostics["local_error"] = local_error
        raise
    finally:
        telemetry.record_provider(
            provider,
            capability,
            model
            if model and re.fullmatch(r"[A-Za-z0-9_.:/@+ -]{1,160}", model)
            else None,
            at,
            round((time.monotonic() - started) * 1000, 2),
            outcome,
            error,
            _usage(owner) if outcome == "done" else None,
            worker_turn,
            tool_ident,
            diagnostics=diagnostics,
        )


def measure(
    provider: str, capability: str
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Instrument a synchronous, coroutine or streaming adapter method without changing its interface."""

    def decorate(operation: Callable[P, R]) -> Callable[P, R]:
        """Match the transport's execution shape and preserve its metadata."""

        def attempt(owner: object) -> Iterator[None]:
            """Read only the model identifier from the instrumented service."""
            model = getattr(owner, "model", None)
            if model is None:
                model = getattr(getattr(owner, "client", None), "model", None)
            config = getattr(owner, "config", None)
            if model is None and isinstance(config, dict):
                model = config.get("model")
            with provider_attempt(
                provider,
                capability,
                model if isinstance(model, str) else None,
                owner=owner,
                operation=operation.__name__,
            ):
                yield

        measured = contextmanager(attempt)
        if inspect.isasyncgenfunction(operation):
            async_operation = cast(Callable[P, AsyncGenerator[object, None]], operation)

            @wraps(operation)
            async def stream(
                *args: P.args, **kwargs: P.kwargs
            ) -> AsyncGenerator[object, None]:
                """Measure the full lifetime of the returned stream, including early closure."""
                with measured(args[0] if args else None):
                    async with aclosing(async_operation(*args, **kwargs)) as output:
                        async for item in output:
                            yield item

            return cast(Callable[P, R], stream)
        if inspect.iscoroutinefunction(operation):

            @wraps(operation)
            async def coroutine(*args: P.args, **kwargs: P.kwargs) -> object:
                """Measure the awaited call."""
                with measured(args[0] if args else None):
                    return await operation(*args, **kwargs)

            return cast(Callable[P, R], coroutine)

        @wraps(operation)
        def sync(*args: P.args, **kwargs: P.kwargs) -> R:
            """Measure the blocking call."""
            with measured(args[0] if args else None):
                return operation(*args, **kwargs)

        return sync

    return decorate


def measure_tool(
    operation: Callable[P, AsyncGenerator[Part, None]],
) -> Callable[P, AsyncGenerator[Part, None]]:
    """Measure one validated tool execution and link searches to its public sources."""

    @wraps(operation)
    async def stream(*args: P.args, **kwargs: P.kwargs) -> AsyncGenerator[Part, None]:
        """Record only the selected function, stage, duration and terminal state."""
        runtime = telemetry.active()
        call = args[1] if len(args) > 1 else kwargs.get("call")
        name = _label(getattr(call, "name", None)) or "tool"
        if runtime is None:
            async with aclosing(operation(*args, **kwargs)) as output:
                async for item in output:
                    yield item
            return
        ident = uuid4().hex
        worker_turn, step = telemetry.turn.get(), telemetry.step.get()
        at, started = time.time(), time.monotonic()

        def begin(conn: sqlite3.Connection) -> None:
            """Create the tool parent before children are published."""
            turn_ident = (
                ensure_turn(conn, runtime.id, worker_turn, at)
                if worker_turn is not None
                else None
            )
            conn.execute(
                """INSERT INTO tool_executions VALUES (?,?,?,?,?,?,0,'running',NULL)
                ON CONFLICT(id) DO UPDATE SET occurred_at=excluded.occurred_at,tool=excluded.tool,step=excluded.step""",
                (ident, runtime.id, turn_ident, at, name, step),
            )

        runtime.put(begin)
        outcome, error = "done", None
        try:
            async with aclosing(operation(*args, **kwargs)) as output:
                while True:
                    token = telemetry.tool.set(ident)
                    try:
                        item = await anext(output)
                    except StopAsyncIteration:
                        break
                    finally:
                        telemetry.tool.reset(token)
                    if isinstance(item, dict):
                        if item.get("phase") == "error":
                            outcome, error = "error", "tool_failed"
                        if (
                            item.get("event") == "research"
                            and item.get("phase") == "done"
                        ):
                            item = {**item, "diagnostic_tool_id": ident}
                    yield item
        except (GeneratorExit, asyncio.CancelledError):
            outcome, error = "uncertain", "interrupted_after_dispatch"
            raise
        except Exception as exc:
            outcome, error = "error", _label(type(exc).__name__)
            raise
        finally:
            duration = round((time.monotonic() - started) * 1000, 2)

            def finish(conn: sqlite3.Connection) -> None:
                """Close the span after publishing its final result."""
                conn.execute(
                    "UPDATE tool_executions SET duration_ms=?,outcome=?,error_code=? WHERE id=?",
                    (duration, outcome, error, ident),
                )

            runtime.put(finish)

    return stream
