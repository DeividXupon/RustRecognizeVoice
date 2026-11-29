"""Run the upstream SearXNG JSON search route over an owned process pipe."""

import json
import sys


def evidence(data: object) -> list[dict[str, str]] | None:
    """Return bounded public fields, omitting the vendor response metadata."""
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    sizes = {"url": 2048, "title": 512, "content": 1024}
    return [
        {
            key: value[:limit]
            for key, limit in sizes.items()
            if isinstance(value := row.get(key), str)
        }
        for row in rows[:32]
        if isinstance(row, dict)
    ]


def main() -> None:
    """Dispatch one local WSGI request per input line and exit when the owner closes stdin."""
    output, sys.stdout = sys.stdout, sys.stderr
    from searx.webapp import app  # type: ignore[import-not-found]

    with app.test_client() as client:
        for line in sys.stdin.buffer:
            params = json.loads(line)
            response = client.get(
                "/search",
                query_string=params,
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            result = (
                evidence(response.get_json()) if response.status_code == 200 else None
            )
            output.write(json.dumps(result, ensure_ascii=False) + "\n")
            output.flush()


if __name__ == "__main__":
    main()
