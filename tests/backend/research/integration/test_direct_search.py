"""Exercise direct search composition with public fixtures and recorded transports."""

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from xupon.adapters.research.ddgs.client import DdgsSearch
from xupon.adapters.research.searxng.client import SearxngSearch
from xupon.adapters.research.searxng.managed import ManagedSearxngSearch
from xupon.adapters.research.searxng.upstream import managed_directory
from xupon.bootstrap.tools import _search_engines
from xupon.features.research.direct import DirectResearch
from xupon.features.research.errors import ResearchError


class DirectSearchTests(unittest.IsolatedAsyncioTestCase):
    """Protect engine order, evidence and turn cancellation without external requests."""

    async def test_default_searxng_does_not_connect_to_a_user_port(self) -> None:
        """Given a standard research profile with the former default address,
        When the worker assembles its search engines,
        Then the SearXNG adapter uses the managed project dependency.
        Source: docs/guides/providers.md#direct-search
        """
        for url in ("", None, "http://127.0.0.1:8080"):
            search = _search_engines({"engines": ["searxng"], "searxng_url": url})
            self.assertIsInstance(search.engines[0], ManagedSearxngSearch)
        custom = _search_engines(
            {"engines": ["searxng"], "searxng_url": "https://search.example.org/custom"}
        )
        self.assertIsInstance(custom.engines[0], SearxngSearch)

    async def test_ddgs_result_is_bounded_and_skips_unsafe_and_duplicate_sources(self):
        """Given DDGS results containing more than ten valid sources, duplicate and local links,
        When the app searches through its first engine,
        Then it keeps ten distinct public sources with bounded excerpts and skips SearXNG.
        Source: docs/guides/providers.md#direct-search
        """
        url = "https://example.org/python"
        sample = {
            "href": url,
            "title": "Python\x1b reference",
            "body": "Guide " * 600,
        }
        rows = [
            dict(sample, href="http://127.0.0.1/private"),
            sample,
            sample,
            *[
                {
                    "href": f"https://example.org/{i}",
                    "title": f"Source {i}",
                    "body": "Excerpt.",
                }
                for i in range(2, 12)
            ],
        ]
        search = DirectResearch([DdgsSearch(), SearxngSearch()])
        with (
            patch("xupon.adapters.research.ddgs.client.DDGS") as ddgs,
            patch.object(SearxngSearch, "search") as second,
        ):
            lookup = ddgs.return_value.__enter__.return_value.text
            lookup.return_value = rows
            result = await search.search("Python guide")
        second.assert_not_called()

        lookup.assert_called_once()
        self.assertEqual(lookup.call_args.kwargs["max_results"], 10)
        self.assertEqual(result["engine"], "DDGS")
        self.assertEqual(
            result["sources"],
            [{"url": url, "title": "Python reference"}]
            + [
                {"url": f"https://example.org/{i}", "title": f"Source {i}"}
                for i in range(2, 11)
            ],
        )
        excerpts = result["text"].split("\n\n")
        self.assertLessEqual(len(excerpts[0].split("\n")[1]), 480)
        self.assertIn("Source 10\nExcerpt.", excerpts)
        self.assertNotIn("Source 11\nExcerpt.", excerpts)

    async def test_ddgs_fills_remaining_sources_from_second_page(self):
        """Given seven DDGS sources followed by a page with duplicates and new sources,
        When the app looks up a public query,
        Then it keeps ten distinct sources in page order.
        Source: docs/guides/providers.md#direct-search
        """
        rows = [
            {
                "href": f"https://example.org/{i}",
                "title": f"Source {i}",
                "body": "Excerpt.",
            }
            for i in range(1, 12)
        ]
        with patch("xupon.adapters.research.ddgs.client.DDGS") as ddgs:
            lookup = ddgs.return_value.__enter__.return_value.text
            lookup.side_effect = [rows[:7], rows[5:]]
            result = await DdgsSearch().search("Python guide")
        self.assertEqual(
            [call.kwargs["page"] for call in lookup.call_args_list], [1, 2]
        )
        self.assertEqual(
            [source["url"] for source in result["sources"]],
            [f"https://example.org/{i}" for i in range(1, 11)],
        )

    async def test_empty_ddgs_falls_back_to_searxng_json(self):
        """Given DDGS returns no usable evidence and SearXNG has one usable page,
        When the Xupon looks up the original public query,
        Then it keeps the first page of SearXNG evidence if its second page is unavailable.
        Source: docs/guides/providers.md#direct-search
        """

        pages = []

        def handle(request):
            self.assertEqual(request.url.path, "/demo/search")
            self.assertEqual(request.url.params["q"], "Python & threading")
            self.assertEqual(request.url.params["format"], "json")
            self.assertTrue(request.url.params["language"])
            page = request.url.params.get("pageno")
            pages.append(page)
            if page == "2":
                return httpx.Response(503)
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://example.org/threads",
                            "title": "Threads",
                            "content": "Start here &amp; read about Python threads.",
                        }
                    ]
                },
            )

        other = SearxngSearch(
            "http://127.0.0.1:8080/demo/", transport=httpx.MockTransport(handle)
        )
        with patch.object(DdgsSearch, "_search", return_value=[]):
            result = await DirectResearch([DdgsSearch(), other]).search(
                "Python & threading"
            )
        self.assertEqual(pages, ["1", "2"])
        self.assertEqual(
            result,
            {
                "engine": "SearXNG",
                "text": "Threads\nStart here & read about Python threads.",
                "sources": [{"title": "Threads", "url": "https://example.org/threads"}],
            },
        )

    async def test_http_failure_reports_only_a_display_safe_message(self):
        """Given a SearXNG endpoint without JSON output,
        When the engine rejects the query,
        Then research fails without exposing the remote response body.
        Source: docs/guides/providers.md#direct-search
        """
        transport = httpx.MockTransport(
            lambda _: httpx.Response(403, text="private marker")
        )
        with self.assertRaises(ResearchError) as caught:
            await DirectResearch([SearxngSearch(transport=transport)]).search("Python")
        self.assertIn("SearXNG", str(caught.exception))
        self.assertNotIn("private marker", str(caught.exception))

    async def test_cancelled_search_skips_remaining_engines(self):
        """Given a pending request with an alternative search engine,
        When a new turn cancels the active request,
        Then no query reaches the remaining engine.
        Source: docs/guides/providers.md#direct-search
        """
        started = asyncio.Event()

        async def handle(_):
            started.set()
            await asyncio.Future()

        search = DirectResearch(
            [SearxngSearch(transport=httpx.MockTransport(handle)), DdgsSearch()]
        )
        with patch.object(DdgsSearch, "search") as second:
            task = asyncio.create_task(search.search("Python"))
            await asyncio.wait_for(started.wait(), timeout=1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        second.assert_not_called()


class ManagedSearchTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the process boundary without installing an upstream service."""

    def setUp(self) -> None:
        """Substitute the test interpreter for the project-managed dependency."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        install = managed_directory(self.root)
        interpreter = install / "venv/bin/python"
        interpreter.parent.mkdir(parents=True)
        interpreter.symlink_to(sys.executable)
        (install / "ready").touch()
        self.vendor = install / "source/searx"
        self.vendor.mkdir(parents=True)
        (self.vendor / "__init__.py").touch()

    async def test_managed_child_receives_pages_without_a_listening_service(
        self,
    ) -> None:
        """Given an installed search dependency that responds to the SearXNG WSGI route,
        When the first page supplies fewer than ten usable results,
        Then the managed child receives both pages and returns their usable sources.
        Source: docs/guides/providers.md#direct-search
        """
        (self.vendor / "webapp.py").write_text(
            """
class Result:
    status_code = 200
    def __init__(self, page):
        self.page = page
    def get_json(self):
        return {"results": [{
            "url": f"https://example.org/page{self.page}",
            "title": "Python",
            "content": "Synthetic documentation",
        }]}

class App:
    def test_client(self):
        return self
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def get(self, path, *, query_string, environ_base):
        assert path == "/search" and query_string["format"] == "json"
        assert query_string["q"] == "Python & threads"
        return Result(query_string["pageno"])

app = App()
""",
            encoding="utf-8",
        )
        result = await ManagedSearxngSearch(self.root).search("Python & threads")
        self.assertEqual(result["engine"], "SearXNG")
        self.assertEqual(
            [item["url"] for item in result["sources"]],
            [
                "https://example.org/page1",
                "https://example.org/page2",
            ],
        )

    async def test_cancelling_managed_search_reaps_its_child(self) -> None:
        """Given a child process that is waiting for upstream search evidence,
        When an obsolete voice turn cancels its search,
        Then the adapter reaps the child before returning cancellation.
        Source: docs/guides/providers.md#direct-search
        """
        pid_file = self.root / "pid"
        worker = self.root / "pending.py"
        worker.write_text(
            "import os, sys, time\n"
            "from pathlib import Path\n"
            "sys.stdin.readline()\n"
            f"Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
            "time.sleep(60)\n",
            encoding="utf-8",
        )
        with patch("xupon.adapters.research.searxng.managed.WORKER", worker):
            task = asyncio.create_task(ManagedSearxngSearch(self.root).search("Python"))
            try:
                async with asyncio.timeout(3):
                    while not pid_file.is_file() or not pid_file.stat().st_size:
                        await asyncio.sleep(0.01)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)
