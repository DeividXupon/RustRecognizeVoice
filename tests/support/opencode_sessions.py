"""Synthetic fixtures for opencode sessions scenarios."""

from xupon.adapters.research.opencode.client import MODEL


CONVERSATION = "a" * 32


NEXT_CONVERSATION = "b" * 32


PAID = MODEL.split("/", 1)[1]


def catalog():
    models = {}
    for ident in ("a-free", "b-free", PAID):
        cost = 0 if ident != PAID else 0.1
        models[ident] = {
            "id": ident,
            "providerID": "opencode",
            "status": "active",
            "cost": {"input": cost, "output": cost},
            "capabilities": {
                "toolcall": True,
                "input": {"text": True},
                "output": {"text": True},
            },
        }
    return {"providers": [{"id": "opencode", "models": models}]}
