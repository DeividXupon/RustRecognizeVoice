"""Behavior tests for opencode research."""

from xupon.adapters.research.opencode.client import (
    MODEL,
)


def result_message(text="A documentação está em [Ratatui](https://ratatui.rs/)."):
    return {
        "info": {"modelID": MODEL.split("/")[1], "providerID": "opencode"},
        "parts": [{"type": "text", "text": text}],
    }


def tool_messages(tool="websearch", status="completed"):
    return [
        {
            "parts": [
                {
                    "type": "tool",
                    "tool": tool,
                    "state": {
                        "status": status,
                        "output": "URL: https://ratatui.rs/",
                        "input": {"query": "Ratatui"},
                    },
                }
            ]
        }
    ]
