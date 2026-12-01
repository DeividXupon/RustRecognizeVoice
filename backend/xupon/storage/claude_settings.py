"""Independent model defaults for Claude Messages and hosted web searches."""

TEXT_MODEL = "claude-sonnet-5-5"
ROUTER_MODEL = "claude-haiku-5-5"
PROVIDER_DEFAULTS = {"claude_model": TEXT_MODEL, "claude_router_model": ROUTER_MODEL}
SEARCH_DEFAULTS = {"claude_search_model": TEXT_MODEL}
