#!/usr/bin/env python3
"""Cria configurações locais a partir dos exemplos sem sobrescrever as existentes."""

import json
import os
from pathlib import Path


def initialize(root):
    created = []
    for source in sorted((Path(root) / "config").glob("*.example.json")):
        content = source.read_text(encoding="utf-8")
        json.loads(content)
        target = source.with_name(source.name.replace(".example.json", ".json"))
        try:
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write(content)
        created.append(target)
    return created


if __name__ == "__main__":
    for path in initialize(Path(__file__).resolve().parents[1]):
        print(f"Criado config/{path.name}; configure seus dados locais.")
