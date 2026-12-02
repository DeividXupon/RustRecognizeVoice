"""Fail over individual language model operations before publishing their result."""

from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from typing import TypeVar

from xupon.provider_chain import ProviderChain
from xupon.conversation.ports import Cancelled, HistoryItem
from xupon.conversation.routing.contracts import (
    Clarification,
    ConfiguredIntentModel,
    RouteContext,
    RouteStep,
    ToolSpec,
)
from xupon.conversation.routing.recovery import (
    TranscriptRecovery,
    TranscriptRecoveryRouter,
)
from xupon.conversation.routing.replies import TextWriter
from xupon.conversation.tools import ToolCall

T = TypeVar("T")


class RouterCascade(ProviderChain[ConfiguredIntentModel]):
    """Retry classification or tool selection without replaying any dispatched tool."""

    async def _call(self, call: Callable[[ConfiguredIntentModel], Awaitable[T]]) -> T:
        """Walk the configured order until a model returns a decision."""
        for name in self.names:
            try:
                return await call(self.get(name))
            except Cancelled:
                raise
            except Exception:
                if name == self.last:
                    raise
        raise AssertionError("empty chain")

    async def complete_structured(
        self,
        operation: str,
        system: str,
        payload: Mapping[str, object],
        schema: dict[str, object],
    ) -> dict[str, object]:
        """Retry a structured operation through the configured provider order."""
        return await self._call(
            lambda router: router.complete_structured(
                operation, system, payload, schema
            )
        )

    async def classify(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> tuple[RouteStep, ...]:
        """Classify the same utterance and context with each attempted router."""
        return await self._call(lambda router: router.classify(text, routes, context))

    async def select(
        self,
        step: RouteStep,
        tools: Sequence[ToolSpec],
        context: RouteContext = (),
        hints: str = "",
    ) -> ToolCall | Clarification:
        """Select among the authorized tools for this step."""
        return await self._call(
            lambda router: router.select(step, tools, context, hints)
        )

    async def recover_transcript(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> TranscriptRecovery | None:
        """Retain the optional transcript repair contract for supporting models."""

        async def repair(router: ConfiguredIntentModel) -> TranscriptRecovery | None:
            """Ask the active model for its optional correction."""
            if isinstance(router, TranscriptRecoveryRouter):
                return await router.recover_transcript(text, routes, context)
            return None

        return await self._call(repair)

    async def aclose(self) -> None:
        """Close the routers used by this worker."""
        for router in self.instances.values():
            await router.aclose()


class WriterCascade(ProviderChain[TextWriter]):
    """Switch writers only until the first visible delta has been delivered."""

    async def write(
        self,
        text: str,
        history: Sequence[HistoryItem],
        evidence: dict[str, object] | None = None,
        *,
        preferences: str = "",
    ) -> AsyncGenerator[str, None]:
        """Replay the authorized prompt and evidence without re-running tool calls."""
        for name in self.names:
            emitted = False
            try:
                async with aclosing(
                    self.get(name).write(
                        text, history, evidence, preferences=preferences
                    )
                ) as result:
                    async for delta in result:
                        if delta:
                            emitted = True
                            yield delta
                return
            except Cancelled:
                raise
            except Exception:
                if emitted or name == self.last:
                    raise

    async def aclose(self) -> None:
        """Close the writers used by this worker."""
        for writer in self.instances.values():
            await writer.aclose()
