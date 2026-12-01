"""Defaults shared by the worker and dashboard for independent OpenAI selections."""

TEXT_MODEL = "gpt-5.4-mini"
ROUTER_MODEL = "gpt-5.4-nano"
TRANSCRIBE_MODEL = "gpt-transcribe"
SPEECH_MODEL = "gpt-realtime-2.1-mini"
VOICE = "marin"

PROVIDER_DEFAULTS = {
    "openai_model": TEXT_MODEL,
    "openai_router_model": ROUTER_MODEL,
    "openai_stt_model": TRANSCRIBE_MODEL,
    "openai_tts_model": SPEECH_MODEL,
    "openai_voice": VOICE,
}
SEARCH_DEFAULTS = {"openai_search_model": TEXT_MODEL}
DEFAULTS = PROVIDER_DEFAULTS | SEARCH_DEFAULTS
