"""Compose a registered text writer and an independently configured intent router."""

from collections.abc import Callable
from dataclasses import dataclass

from xupon.bootstrap.providers import ProviderSettings, ReplyOptions
from xupon.bootstrap.router import build_router
from xupon.conversation.ports import StructuredReply
from xupon.conversation.requests.orchestrator import RequestOrchestrator
from xupon.conversation.routing.replies import RoutedAnswers, TextWriter
from xupon.conversation.tools import ToolServices
from xupon.storage.configuration import request_replan_limit


@dataclass(frozen=True)
class WriterBinding:
    """Bundle the text writer and structured-call capability used by routed replies."""

    writer: TextWriter
    project: str | None = None
    structured_reply: StructuredReply | None = None


def gemini_writer(options: ReplyOptions) -> WriterBinding:
    """Construct a Gemini writer and its structured registration interpreter."""
    from xupon.adapters.llm.gemini.text import GeminiTextWriter

    config = options.settings or ProviderSettings.load()
    writer = GeminiTextWriter(
        options.project, voice_enabled=options.voice_enabled, model=config.gemini_model
    )
    return WriterBinding(writer, writer.project, writer.structured_reply)


def kilo_writer(options: ReplyOptions) -> WriterBinding:
    """Use Kilo for replies and keep private profile registration on Vertex."""
    from xupon.adapters.llm.gemini.structured import structured_reply
    from xupon.adapters.llm.kilo.text import KiloTextWriter

    config = options.settings or ProviderSettings.load()
    writer = KiloTextWriter(config.kilo_model, voice_enabled=options.voice_enabled)
    return WriterBinding(writer, options.project, structured_reply)


def claude_writer(options: ReplyOptions) -> WriterBinding:
    """Bind the Claude writer to the configured reply model and voice mode."""
    from xupon.adapters.llm.claude.text import ClaudeTextWriter
    from xupon.adapters.llm.gemini.structured import structured_reply

    config = options.settings or ProviderSettings.load()
    writer = ClaudeTextWriter(config.claude_model, voice_enabled=options.voice_enabled)
    return WriterBinding(writer, options.project, structured_reply)


def openai_writer(options: ReplyOptions) -> WriterBinding:
    """Build an OpenAI text writer while preserving the private registration workflow."""
    from xupon.adapters.llm.gemini.structured import structured_reply
    from xupon.adapters.llm.openai.text import OpenAITextWriter

    config = options.settings or ProviderSettings.load()
    writer = OpenAITextWriter(config.openai_model, voice_enabled=options.voice_enabled)
    return WriterBinding(writer, options.project, structured_reply)


def routed_replies(
    options: ReplyOptions, build_writer: Callable[[ReplyOptions], WriterBinding]
) -> RoutedAnswers:
    """Combine the independent router, writer and tools for batch or streaming delivery."""
    router = build_router(options.project, settings=options.settings)
    config = options.settings or ProviderSettings.load()
    names = config.chain("llm", config.llm)
    if len(names) > 1:
        from xupon.conversation.routing.cascade import WriterCascade
        from xupon.adapters.llm.gemini.structured import structured_reply

        factories = {
            "claude": lambda: claude_writer(options).writer,
            "openai": lambda: openai_writer(options).writer,
            "gemini": lambda: gemini_writer(options).writer,
            "kilo": lambda: kilo_writer(options).writer,
        }
        binding = WriterBinding(
            WriterCascade({name: factories[name] for name in names}, "writer"),
            options.project,
            structured_reply,
        )
    else:
        binding = build_writer(options)
    services = ToolServices(options.research, options.weather, options.calendar)
    return RoutedAnswers(
        RequestOrchestrator(router, max_replans=request_replan_limit()),
        binding.writer,
        services,
        options.people,
        binding.project,
        binding.structured_reply,
    )
