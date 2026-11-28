"""Select eligible models and verify that cited public URLs have tool evidence."""

import ipaddress
import math
import re
from urllib.parse import urlsplit

from xupon.adapters.research.opencode.settings import MODEL
from xupon.bootstrap.regional import message as localized
from xupon.features.research.errors import ResearchError


def public_url(value: object) -> str | None:
    """Accept a public HTTP(S) citation and discard invalid or private destinations."""
    if not isinstance(value, str) or len(value) > 2048:
        return None
    value = value.rstrip(".,;:!?)]}")
    try:
        url = urlsplit(value)
        if (url.scheme not in ("http", "https") or not url.hostname
                or url.username or url.password or any(ord(c) < 32 for c in value)):
            return None
        host = url.hostname.casefold().rstrip(".")
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            if "." not in host or host.replace(".", "").isdigit():
                return None
        return value
    except ValueError:
        return None


def free_models(catalog: object) -> list[str]:
    """Select candidates from advertised capabilities and zero-cost metadata in the current catalogue."""
    providers = catalog.get("providers", catalog.get("all")) if isinstance(catalog, dict) else None
    if not isinstance(providers, list):
        raise ResearchError(localized("client.unable_to_check_the_free_models"))
    providers = [item for item in providers if isinstance(item, dict) and item.get("id") == "opencode"]
    if len(providers) != 1 or not isinstance(providers[0].get("models"), dict):
        raise ResearchError(localized("client.the_catalog_returned_no_opencode_console"))

    def zero_cost(value: object) -> bool:
        """Require every nested listed price to be finite and zero."""
        if isinstance(value, dict):
            return bool(value) and all(zero_cost(item) for item in value.values())
        return type(value) in (int, float) and value == 0 and math.isfinite(value)

    result = []
    for key, model in providers[0]["models"].items():
        if (not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", key)
                or not isinstance(model, dict) or model.get("id") != key
                or model.get("providerID") != "opencode" or model.get("status") != "active"):
            continue
        cost, capabilities = model.get("cost"), model.get("capabilities")
        if (not isinstance(cost, dict) or not {"input", "output"}.issubset(cost)
                or not zero_cost(cost) or not isinstance(capabilities, dict)
                or capabilities.get("toolcall") is not True
                or not isinstance(capabilities.get("input"), dict)
                or capabilities["input"].get("text") is not True
                or not isinstance(capabilities.get("output"), dict)
                or capabilities["output"].get("text") is not True):
            continue
        result.append("opencode/" + key)
    return sorted(set(result))


def research_result(reply: object, messages: object, expected_model: str = MODEL) -> dict[str, object]:
    """Extract bounded answer text and cite only public URLs present in completed tool evidence."""
    info = reply.get("info", {}) if isinstance(reply, dict) else {}
    if (not isinstance(reply, dict) or not isinstance(info, dict) or info.get("error")
            or info.get("modelID") != expected_model.split("/", 1)[1]
            or info.get("providerID") != "opencode"):
        raise ResearchError(localized("client.opencode_could_not_complete_research_using"))
    parts = reply.get("parts")
    if not isinstance(parts, list) or any(not isinstance(part, dict) for part in parts):
        raise ResearchError(localized("client.the_model_returned_an_invalid_research"))
    text = "\n".join(part.get("text", "") for part in parts
                     if part.get("type") == "text" and isinstance(part.get("text"), str)).strip()
    if not text:
        raise ResearchError(localized("client.opencode_did_not_return_a_research"))
    completed = []
    for message in messages if isinstance(messages, list) else []:
        if not isinstance(message, dict) or not isinstance(message.get("parts", []), list):
            raise ResearchError(localized("client.the_model_returned_invalid_research_records"))
        for part in message.get("parts", []):
            if not isinstance(part, dict):
                raise ResearchError(localized("client.the_model_returned_invalid_research_records"))
            if part.get("type") != "tool":
                continue
            state = part.get("state", {})
            if not isinstance(state, dict) or not isinstance(state.get("input", {}), dict):
                raise ResearchError(localized("client.the_model_returned_invalid_research_records"))
            if state.get("status") == "completed":
                if part.get("tool") not in ("websearch", "webfetch"):
                    raise ResearchError(localized("client.opencode_attempted_to_use_a_tool"))
                completed.append(part)
    if not completed:
        raise ResearchError(localized("client.opencode_did_not_confirm_a_web"))
    sources = []
    seen = set()
    evidence = "\n".join(str(p["state"].get("output", ""))[:50_000] + "\n"
                         + str(p["state"].get("input", {}).get("url", "")) for p in completed)
    observed = {url for raw in re.findall(r"https?://[^\s<>\"']+", evidence)
                if (url := public_url(raw))}
    for title, raw in re.findall(r"\[([^\]\n]{1,180})\]\((https?://[^\s<>]+)\)", text):
        if (url := public_url(raw)) and url in observed and url not in seen:
            seen.add(url)
            sources.append(dict(title=title, url=url))
    for raw in re.findall(r"https?://[^\s<>\"']+", evidence):
        if (url := public_url(raw)) and url not in seen:
            seen.add(url)
            sources.append(dict(title=urlsplit(url).hostname, url=url))
    if not sources:
        raise ResearchError(localized("client.no_verifiable_sources_were_found_try"))
    return dict(text=text[:12000], sources=sources[:8])
