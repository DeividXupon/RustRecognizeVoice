"""Apply staged dashboard file changes and restore earlier writes on failure."""

import tempfile
from pathlib import Path


def replace_files(updates: dict[Path, bytes | None]) -> None:
    """Stage every write before publishing and restore earlier files if replacement fails."""
    staged: dict[Path, Path] = {}
    originals: dict[Path, bytes | None] = {}
    applied: list[Path] = []
    try:
        for path, content in updates.items():
            originals[path] = path.read_bytes() if path.exists() else None
            if content is None:
                continue
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
                staged[path] = Path(output.name)
                output.write(content)
        for path in updates:
            if path in staged:
                staged[path].replace(path)
            else:
                path.unlink(missing_ok=True)
            applied.append(path)
    except OSError:
        for path in reversed(applied):
            previous = originals[path]
            if previous is None:
                path.unlink(missing_ok=True)
            else:
                replace_files({path: previous})
        raise
    finally:
        for temp in staged.values():
            temp.unlink(missing_ok=True)
