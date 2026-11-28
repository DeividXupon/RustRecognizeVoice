"""Synthetic fixtures for streaming scenarios."""

import asyncio
import base64
import json
import httpx


async def fragments(items):
    for item in items:
        yield item


class BytesStream(httpx.AsyncByteStream):
    def __init__(self, chunks, gate=None):
        self.chunks, self.gate = chunks, gate
        self.closed = False
        self.waiting = asyncio.Event()

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        if self.gate:
            self.waiting.set()
            await self.gate.wait()

    async def aclose(self):
        self.closed = True


def event(text=None, finish=None, **extra):
    candidate = {"content": {"parts": [{"text": text}] if text else []}}
    if finish:
        candidate["finishReason"] = finish
    return (
        "data: "
        + json.dumps({"candidates": [candidate], **extra}, ensure_ascii=False)
        + "\r\n\r\n"
    ).encode()


class FakeSocket:
    def __init__(self, early=False, fail_after_audio=False):
        self.sent = []
        self.incoming = asyncio.Queue()
        self.closed = False
        self.early = early
        self.fail_after_audio = fail_after_audio
        self.sent_audio = False

    async def send(self, message):
        data = json.loads(message)
        self.sent.append(data)
        if (
            (data.get("inputs") and self.early and not self.sent_audio)
            or data.get("close_socket")
            and not self.sent_audio
        ):
            self.sent_audio = True
            await self.incoming.put(
                json.dumps({"audio": base64.b64encode(b"\x01\x00\x02").decode()})
            )
            await self.incoming.put(
                json.dumps({"audio": base64.b64encode(b"\x00").decode()})
            )
            if self.fail_after_audio:
                await self.incoming.put(
                    json.dumps({"error": "private detail", "code": "unsupported_model"})
                )
        if data.get("close_socket") and not self.fail_after_audio:
            await self.incoming.put(json.dumps({"is_final": True}))

    async def recv(self):
        return await self.incoming.get()

    async def close(self):
        self.closed = True
