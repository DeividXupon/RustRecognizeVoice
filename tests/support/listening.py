"""Behavior tests for listening feedback."""

import json
from xupon.conversation.tool_dispatch import RESPONSE_FUNCTION


def response_event(text, kind="esclarecimento"):
    data = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "functionCall": {
                                "name": RESPONSE_FUNCTION,
                                "args": {"tipo": kind, "texto": text},
                            }
                        }
                    ]
                },
                "finishReason": "STOP",
            }
        ]
    }
    return ("data: " + json.dumps(data) + "\n\n").encode()


class Detector:
    def __init__(self, probability):
        self.probability = probability
        self.result = None

    def reset(self):
        self.result = None

    def poll(self):
        result, self.result = self.result, None
        return result

    def submit(self, token, audio):
        self.result = dict(
            token=token, probability=self.probability, duration_ms=1, error=""
        )

    def close(self, **kwargs):
        pass
