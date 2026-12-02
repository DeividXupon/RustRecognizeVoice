"""Build an isolated intent model with a capability-specific configuration."""

from collections.abc import Callable, Mapping

from xupon.bootstrap.providers import ProviderSettings, selected
from xupon.conversation.routing.contracts import ConfiguredIntentModel

RouterFactory = Callable[[str | None, ProviderSettings], ConfiguredIntentModel]


def gemini_router(
    project: str | None, settings: ProviderSettings
) -> ConfiguredIntentModel:
    """Construct the dedicated Vertex intent model with its own prompt context."""
    if (
        "gemini" in settings.chain("llm", settings.llm)
        and settings.router_model == settings.gemini_model
    ):
        raise ValueError("The router model must differ from the reply model")
    from xupon.adapters.auth.google.credentials import get_google_auth
    from xupon.adapters.auth.google.project import resolve_project
    from xupon.adapters.intent_routing.gemini.client import VertexClient
    from xupon.adapters.intent_routing.gemini.router import GeminiIntentRouter
    from xupon.bootstrap.regional import regional

    client = VertexClient(
        resolve_project(project), settings.router_model, get_google_auth()
    )
    return GeminiIntentRouter(client, regional().speech_language)


def kilo_router(
    project: str | None, settings: ProviderSettings
) -> ConfiguredIntentModel:
    """Build intent routing with the Kilo key and the independently selected model."""
    from xupon.adapters.intent_routing.kilo.router import KiloIntentRouter
    from xupon.bootstrap.regional import regional

    return KiloIntentRouter(settings.kilo_router_model, regional().speech_language)


def groq_router(
    project: str | None, settings: ProviderSettings
) -> ConfiguredIntentModel:
    """Build intent routing with the configured Groq model."""
    from xupon.adapters.intent_routing.groq.router import GroqIntentRouter
    from xupon.bootstrap.regional import regional

    return GroqIntentRouter(settings.groq_router_model, regional().speech_language)


def openrouter_router(
    project: str | None, settings: ProviderSettings
) -> ConfiguredIntentModel:
    """Build intent routing with the configured OpenRouter model."""
    from xupon.adapters.intent_routing.openrouter.router import OpenRouterIntentRouter
    from xupon.bootstrap.regional import regional

    return OpenRouterIntentRouter(
        settings.openrouter_router_model, regional().speech_language
    )


def claude_router(
    project: str | None, settings: ProviderSettings
) -> ConfiguredIntentModel:
    """Bind Claude tool use to the independent intent model."""
    from xupon.adapters.intent_routing.claude.router import ClaudeIntentRouter
    from xupon.bootstrap.regional import regional

    return ClaudeIntentRouter(settings.claude_router_model, regional().speech_language)


def openai_router(
    project: str | None, settings: ProviderSettings
) -> ConfiguredIntentModel:
    """Bind native tool selection to the installation's OpenAI routing model."""
    from xupon.adapters.intent_routing.openai.router import OpenAIIntentRouter
    from xupon.bootstrap.regional import regional

    return OpenAIIntentRouter(settings.openai_router_model, regional().speech_language)


def build_router(
    project: str | None,
    *,
    settings: ProviderSettings | None = None,
    factories: Mapping[str, RouterFactory] | None = None,
) -> ConfiguredIntentModel:
    """Resolve the configured intent provider and the route-history budget."""
    config = settings if settings is not None else ProviderSettings.load()
    registry = (
        factories
        if factories is not None
        else {
            "gemini": gemini_router,
            "kilo": kilo_router,
            "groq": groq_router,
            "openrouter": openrouter_router,
            "claude": claude_router,
            "openai": openai_router,
        }
    )
    names = config.chain("router", config.router)
    if len(names) > 1:
        from functools import partial
        from xupon.conversation.routing.cascade import RouterCascade

        return RouterCascade(
            {
                name: partial(
                    selected(registry, name, "intent router"), project, config
                )
                for name in names
            },
            "routing",
        )
    factory = selected(registry, config.router, "intent router")
    return factory(project, config)
