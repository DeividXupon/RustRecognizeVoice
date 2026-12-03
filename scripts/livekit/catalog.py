"""Register production adapter checks and derive CI selection from the same catalog."""

import ast
from dataclasses import dataclass
from pathlib import Path

from testkit.catalog import ROOT as ROOT, behavior


@dataclass(frozen=True)
class Probe:
    """A bounded live scenario and the minimum environment needed to run it."""

    key: str
    module: str
    function: str
    account: str
    required: tuple[str, ...]
    seconds: int
    local_only: bool = False
    optional: tuple[str, ...] = ()

    @property
    def owner(self) -> str:
        """Map the public selector to its production capability and provider."""
        return self.key.replace(".", "/")

    def evidence(self) -> tuple[str, str]:
        """Read the scenario without importing a vendor SDK or opening a device."""
        path = ROOT / "scripts/livekit" / (self.module + ".py")
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.AsyncFunctionDef) and node.name == self.function:
                return behavior(ast.get_docstring(node) or "", str(path))
        raise ValueError(f"Missing live scenario for {self.key}")


ELEVEN = ("ELEVENLABS_API_KEY",)
GOOGLE = ("GOOGLE_CLOUD_PROJECT", "GOOGLE_APPLICATION_CREDENTIALS")
ANTHROPIC = ("ANTHROPIC_API_KEY",)
OPENAI = ("OPENAI_API_KEY",)
CASES = (
    Probe("stt.elevenlabs", "speech", "recognize", "elevenlabs", ELEVEN, 45),
    Probe(
        "stt.groq",
        "speech",
        "recognize",
        "groq",
        ("GROQ_API_KEY",),
        45,
        local_only=True,
    ),
    Probe("stt.openai", "speech", "recognize", "openai", OPENAI, 45, local_only=True),
    Probe("stt.google", "speech", "recognize", "google", GOOGLE, 45),
    Probe(
        "stt.uncloseai",
        "speech",
        "recognize_parakeet",
        "local_model",
        (),
        300,
        local_only=True,
    ),
    Probe(
        "tts.elevenlabs",
        "speech",
        "synthesize",
        "elevenlabs",
        (*ELEVEN, "XUPON_TTS_VOICE_ID"),
        45,
    ),
    Probe(
        "tts.openai",
        "speech",
        "synthesize_openai",
        "openai",
        OPENAI,
        100,
        local_only=True,
        optional=("XUPON_OPENAI_TTS_MODEL",),
    ),
    Probe(
        "tts.piper",
        "speech",
        "synthesize_piper",
        "local",
        (),
        90,
        local_only=True,
        optional=("XUPON_PIPER_PORT",),
    ),
    Probe(
        "speaker_identification.elevenlabs",
        "speech",
        "identify",
        "elevenlabs",
        (*ELEVEN, "XUPON_LIVE_SPEAKER_ID"),
        40,
    ),
    Probe(
        "speaker_identification.sherpa_onnx",
        "speaker",
        "identify_sherpa",
        "local_model",
        (),
        90,
        local_only=True,
    ),
    Probe("intent_routing.gemini", "services", "route", "google", GOOGLE, 75),
    Probe(
        "intent_routing.kilo",
        "services",
        "route_kilo",
        "public",
        (),
        75,
        local_only=True,
    ),
    Probe(
        "intent_routing.groq",
        "services",
        "route_with_api_key",
        "groq",
        ("GROQ_API_KEY",),
        75,
        local_only=True,
    ),
    Probe(
        "intent_routing.openai",
        "services",
        "route_with_api_key",
        "openai",
        OPENAI,
        75,
        local_only=True,
    ),
    Probe(
        "intent_routing.openrouter",
        "services",
        "route_with_api_key",
        "openrouter",
        ("OPENROUTER_API_KEY",),
        75,
        local_only=True,
    ),
    Probe(
        "intent_routing.claude",
        "services",
        "route_with_api_key",
        "claude",
        ANTHROPIC,
        75,
        local_only=True,
    ),
    Probe(
        "llm.claude",
        "services",
        "write_claude",
        "claude",
        ANTHROPIC,
        75,
        local_only=True,
    ),
    Probe(
        "research.claude",
        "direct_search",
        "claude",
        "claude",
        ANTHROPIC,
        75,
        local_only=True,
    ),
    Probe("llm.gemini", "services", "write", "google", GOOGLE, 50),
    Probe(
        "llm.openai", "services", "write_openai", "openai", OPENAI, 60, local_only=True
    ),
    Probe("llm.kilo", "services", "write_kilo", "public", (), 50),
    # Two adapter deadlines of 20 seconds, a retry delay and process startup.
    Probe("weather.open_meteo", "services", "forecast", "public", (), 50),
    Probe("holidays.brasilapi", "services", "holidays", "public", (), 30),
    Probe("research.ddgs", "direct_search", "ddgs", "public", (), 25, local_only=True),
    Probe(
        "research.exa",
        "direct_search",
        "exa",
        "exa",
        ("EXA_API_KEY",),
        25,
        local_only=True,
    ),
    Probe(
        "research.openai",
        "direct_search",
        "openai",
        "openai",
        OPENAI,
        45,
        local_only=True,
    ),
    Probe(
        "research.searxng",
        "direct_search",
        "searxng",
        "public",
        (),
        25,
        local_only=True,
        optional=("XUPON_LIVE_SEARXNG_URL",),
    ),
    Probe(
        "notifications.ntfy",
        "services",
        "notify",
        "ntfy",
        ("XUPON_LIVE_NTFY_TOPIC",),
        40,
    ),
)
# These adapters are covered by hardware, model or offline contracts.
OTHER_COVERAGE = {
    "audio/portaudio": "audio.microphone",
    "audio/windows_host": "audio.windows_host",
    "wake_word/openwakeword": "tests/backend/wake/integration/test_detector_reset.py",
    "auth/claude": "llm.claude",
    "auth/openai": "llm.openai",
    "stt/_multipart": "stt.openai",
    "auth/_bearer": "stt.groq",
    "auth/google": "stt.google",
    "auth/elevenlabs": "stt.elevenlabs",
    "intent_routing/_chat_completions": "tests/backend/adapters/intent_routing/test_chat_completions_router.py",
    "intent_routing/_structured_outputs": "tests/backend/adapters/intent_routing/test_structured_model.py",
}


def validate_coverage(adapters: Path = ROOT / "backend/xupon/adapters") -> None:
    """Fail the offline gate when an adapter or referenced scenario has no owner."""
    from livekit.hardware import HARDWARE
    from testkit.validation import validate_source

    registered = {c.key for c in CASES}
    if len(registered) != len(CASES):
        raise ValueError("Duplicate live selector")
    for case in CASES:
        validate_source(case.evidence()[1])
    for trial in HARDWARE.values():
        validate_source(trial.evidence()[1])
    for reference in OTHER_COVERAGE.values():
        if reference not in registered and reference not in HARDWARE:
            validate_source(reference)
    actual = {
        "/".join(p.relative_to(adapters).parts[:2])
        for p in adapters.glob("*/*/**/*.py")
    }
    expected = {c.owner for c in CASES} | OTHER_COVERAGE.keys()
    if difference := actual ^ expected:
        raise ValueError(f"Update live adapter coverage for {sorted(difference)}")
