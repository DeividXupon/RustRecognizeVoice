"""Own the invocation of the project-installed SearXNG search process."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from xupon.adapters.research.searxng.upstream import (
    WORKER,
    child_environment,
    managed_directory,
)
from xupon.bootstrap.regional import message, regional
from xupon.features.research.direct import paged_search
from xupon.features.research.errors import ResearchError
from xupon.storage.provider_details import ProviderFailure, payload_details
from xupon.storage.spans import measure

RESPONSE_BYTES = 512 * 1024
EXIT_TIMEOUT_SECONDS = 0.25


async def finish(process: asyncio.subprocess.Process) -> None:
    """Close the input pipe and bound cleanup even during a cancelled request."""
    if process.stdin is not None:
        process.stdin.close()
    try:
        await asyncio.wait_for(process.wait(), EXIT_TIMEOUT_SECONDS)
    except TimeoutError:
        pass
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()


class ManagedSearxngSearch:
    """Search with an isolated local SearXNG process that has no listening socket."""

    name = "SearXNG"

    def __init__(self, root: Path | None = None) -> None:
        """Select the installation created by the normal setup command."""
        self.installation = managed_directory(root or Path.cwd())

    @measure("searxng", "research")
    async def search(self, query: str) -> dict[str, object]:
        """Start one child for up to two pages, with the standard search deadline."""
        if not (self.installation / "ready").is_file():
            raise ResearchError(message("research.searxng_setup_required"))
        language = regional().speech_language
        with TemporaryDirectory(prefix="xupon-searxng-") as directory:
            try:
                process = await asyncio.create_subprocess_exec(
                    str(self.installation / "venv/bin/python"),
                    str(WORKER),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    cwd=self.installation / "source",
                    env=child_environment(self.installation, Path(directory)),
                    limit=RESPONSE_BYTES,
                )
            except OSError as error:
                raise ResearchError(
                    message("research.searxng_setup_required")
                ) from error
            assert process.stdin is not None and process.stdout is not None
            writer, reader = process.stdin, process.stdout

            async def fetch(page: int) -> object:
                """Send a public query over stdin and decode the child's selected evidence fields."""
                request = {
                    "q": query,
                    "language": language,
                    "pageno": page,
                    "format": "json",
                }
                try:
                    writer.write(
                        json.dumps(request, ensure_ascii=False).encode() + b"\n"
                    )
                    await writer.drain()
                    result: object = json.loads(await reader.readline())
                except (OSError, ValueError) as error:
                    raise ResearchError(
                        message("research.engine_unavailable", engine=self.name)
                    ) from error
                if not isinstance(result, list):
                    rejection = ResearchError(
                        message("research.engine_unavailable", engine=self.name)
                    )
                    if (
                        isinstance(result, dict)
                        and type(status := result.get("http_status")) is int
                    ):
                        raw = result.get("error_body")
                        details = (
                            payload_details(
                                raw, truncated=result.get("truncated") is True
                            )
                            if isinstance(raw, str)
                            else {}
                        )
                        raise rejection from ProviderFailure(
                            {"reason": "http_error", "http_status": status, **details}
                        )
                    raise rejection
                return result

            try:
                return await paged_search(
                    self.name, fetch, url_key="url", snippet_key="content"
                )
            finally:
                await finish(process)
