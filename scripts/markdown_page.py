"""Render Markdown links and stable GitHub heading anchors for offline verification."""

from html.parser import HTMLParser

from github_slugger import GithubSlugger
from markdown_it import MarkdownIt

MARKDOWN = MarkdownIt("commonmark").enable(["table", "strikethrough"])
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


class Page(HTMLParser):
    """Collect rendered links and heading text, including explicit HTML anchors and reference links."""

    def __init__(self, markdown: str) -> None:
        """Parse rendered Markdown and retain links, anchors and heading text for the offline checker."""
        super().__init__()
        self.anchors: set[str] = set()
        self.links: list[str] = []
        self._slugger = GithubSlugger()
        self._heading: list[str] | None = None
        self.feed(MARKDOWN.render(markdown))
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Collect link targets and explicit anchors while tracking heading boundaries."""
        fields = dict(attrs)
        if tag in HEADINGS:
            self._heading = []
        if element_id := fields.get("id"):
            self.anchors.add(element_id)
        if tag == "a" and (name := fields.get("name")):
            self.anchors.add(name)
        if tag in ("a", "img"):
            link = fields.get("href" if tag == "a" else "src")
            if link:
                self.links.append(link)

    def handle_data(self, data: str) -> None:
        """Accumulate visible text for the current heading slug."""
        if self._heading is not None:
            self._heading.append(data)

    def handle_endtag(self, tag: str) -> None:
        """Finalize the heading anchor when its closing tag is reached."""
        if tag in HEADINGS and self._heading is not None:
            self.anchors.add(self._slugger.slug("".join(self._heading).strip()))
            self._heading = None
