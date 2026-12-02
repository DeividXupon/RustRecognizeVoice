"""Share a valid understanding, tool policy and evaluation across weather wire fixtures."""

from unittest.mock import AsyncMock, Mock


def weather_output(operation, text, arguments):
    """Return a synthetic result for one stage of a forecast request."""
    if operation == "understand_intent":
        return {
            "goal": "Provide a forecast for the requested place.",
            "intent": "information_retrieval",
            "explicit_requirements": ["Provide the forecast."],
            "entities": {"local": arguments["local"]},
            "constraints": [],
            "preferences": [],
            "implicit_inferences": [],
        }
    if operation == "decide_policy":
        return {
            "ambiguity": {"blocking": False, "missing_required_information": []},
            "assumptions": [],
            "risk": {"action_risk": "low", "wrong_assumption_cost": "low"},
            "reason": "The forecast answers the request.",
            "decision": "execute_tool",
            "action": {
                "tool": "consultar_clima",
                "arguments": arguments,
                "source_quote": text,
            },
        }
    if operation == "evaluate_result":
        return {
            "goal_satisfied": True,
            "requirements_satisfied": [0],
            "unmet_requirements": [],
            "reason": "The forecast supplies the requested weather.",
            "can_replan": False,
            "decision": "finalize",
            "feedback": "",
            "candidate_supported": True,
        }
    raise ValueError("Unexpected structured weather operation")


def weather_model(text, arguments):
    """Provide a structured forecast model while testing a replacement writer."""
    return Mock(
        complete_structured=AsyncMock(
            side_effect=lambda operation, _system, payload, _schema: weather_output(
                operation, text, arguments
            )
        ),
        aclose=AsyncMock(),
    )
