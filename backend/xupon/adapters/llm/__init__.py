"""Shared server-sent event framing for text model transports."""

import codecs
from collections.abc import AsyncGenerator, AsyncIterable

from xupon.conversation.ports import AnswerError


async def sse_data(
    chunks: AsyncIterable[bytes], *, size_error: str, event_error: str
) -> AsyncGenerator[str, None]:
    """Decode bounded SSE records across fragmented UTF-8 and CRLF boundaries."""
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    pending = ""
    fields: list[str] = []
    total = 0

    def line_data(line: str) -> None:
        """Accumulate data fields for one SSE record across transport chunks."""
        if line.startswith("data:"):
            fields.append(line[5:].removeprefix(" "))

    async for chunk in chunks:
        total += len(chunk)
        if total > 2_000_000:
            raise AnswerError(size_error)
        pending += decoder.decode(chunk)
        while "\n" in pending:
            line, pending = pending.split("\n", 1)
            line = line.removesuffix("\r")
            if not line:
                if fields:
                    yield "\n".join(fields)
                    fields.clear()
            else:
                line_data(line)
        if len(pending) > 262144 or sum(map(len, fields)) > 262144:
            raise AnswerError(event_error)
    pending += decoder.decode(b"", final=True)
    if pending:
        line_data(pending.removesuffix("\r"))
    if fields:
        yield "\n".join(fields)
