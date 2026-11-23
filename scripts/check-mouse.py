#!/usr/bin/env python3
"""Mostra apenas eventos de mouse recebidos pelo SSH/terminal, sem abrir áudio."""
import os
from pathlib import Path
import re
import select
import sys
import termios
import time
import tty


def main():
    if not sys.stdin.isatty():
        raise SystemExit("Execute este teste no terminal em que os cliques falham.")
    pattern = re.compile(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])|\x1b\[M([\s\S]{3})")
    names = {0: "ESQUERDO", 1: "MEIO", 2: "DIREITO", 3: "SOLTO"}
    counts = dict.fromkeys(("ESQUERDO", "MEIO", "DIREITO"), 0)
    path = Path(__file__).resolve().parent.parent / "logs" / "mouse-check.log"
    path.parent.mkdir(exist_ok=True)
    original = termios.tcgetattr(sys.stdin)
    pending = b""
    with path.open("w") as log:
        def report(message):
            print(message, end="\r\n", flush=True)
            log.write(message + "\n")
            log.flush()

        report("Clique ESQUERDO, DIREITO e MEIO dentro deste terminal. Q encerra (limite: 45 s).")
        report("O teste registra somente cliques, sem áudio ou texto digitado.")
        try:
            tty.setraw(sys.stdin)
            # Mesmos modos solicitados pelo Crossterm no painel.
            print("\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1015h\x1b[?1006h", end="", flush=True)
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if not select.select([sys.stdin], [], [], 0.1)[0]:
                    continue
                data = os.read(sys.stdin.fileno(), 4096)
                if not data:
                    break
                pending += data
                while (match := pattern.search(pending)) is not None:
                    if match[5] is not None:
                        code, x, y = (value - 32 for value in match[5])
                        released = (code & 3) == 3
                    else:
                        code, x, y = map(int, match.group(1, 2, 3))
                        released = match[4] == b"m"
                    if not (code & (32 | 64 | 128)):
                        name = names[code & 3]
                        report(f'{name}: {"soltou" if released else "pressionou"} ({x}, {y})')
                        if not released and name in counts:
                            counts[name] += 1
                    pending = pending[match.end():]
                if b"q" in pending.lower() or b"\x03" in pending:
                    break
                pending = pending[-128:]
        finally:
            print("\x1b[?1006l\x1b[?1015l\x1b[?1003l\x1b[?1002l\x1b[?1000l", end="", flush=True)
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, original)
        report("Recebidos: " + ", ".join(f"{name}={count}" for name, count in counts.items()))
        if not counts["MEIO"]:
            report("Nenhum clique do MEIO chegou ao programa nesta sessão.")
        report(f"Resultado salvo em {path}")


if __name__ == "__main__":
    main()
