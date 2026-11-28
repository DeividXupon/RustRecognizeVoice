"""Synthetic fixtures for intent router scenarios."""

import json


class Token:
    async def token(self):
        return "synthetic-token"


def candidate(*parts, finish="STOP"):
    return {"candidates": [{"finishReason": finish, "content": {"parts": list(parts)}}]}


def decision(*steps):
    return candidate({"text": json.dumps({"steps": list(steps)}, ensure_ascii=False)})


def function(name, arguments):
    return candidate(
        {"functionCall": {"name": name, "args": arguments, "id": "call-1"}}
    )
