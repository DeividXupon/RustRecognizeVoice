"""Share a compact policy shape for providers with constrained JSON decoders."""

from xupon.conversation.routing.structured_model import structured_result


_OBJECT: dict[str, object] = {"type": "object"}
ENCODED_ARGUMENTS_INSTRUCTION = (
    "\nReturn each tool action's arguments as a JSON string encoding the object "
    "specified by its inputSchema. Keep the rest of the decision as a JSON object."
)


def policy_response_schema(schema: dict[str, object]) -> dict[str, object]:
    """Share one tool action shape on the wire while retaining local argument validation."""
    fields = schema.get("properties")
    if not isinstance(fields, dict):
        return schema
    action = fields.get("action")
    remaining = fields.get("remaining_actions")
    if not isinstance(action, dict) or not isinstance(remaining, dict):
        return schema
    branches, step = action.get("anyOf"), remaining.get("items")
    if not isinstance(branches, list) or not isinstance(step, dict):
        return schema
    step_fields = step.get("properties")
    if not isinstance(step_fields, dict):
        return schema
    alternatives: list[object] = []
    names: list[str] = []
    for branch in branches:
        props = branch.get("properties") if isinstance(branch, dict) else None
        tool = props.get("tool") if isinstance(props, dict) else None
        options = tool.get("enum") if isinstance(tool, dict) else None
        if isinstance(options, list) and all(isinstance(name, str) for name in options):
            names.extend(options)
        else:
            alternatives.append(branch)
    if not names:
        return schema
    # A single tool shape keeps the decoded grammar small.
    # The request already describes each installed tool's complete input schema.
    alternatives.append(
        {
            "type": "object",
            "properties": {
                "tool": {"type": "string", "enum": names},
                "arguments": {
                    "type": "string",
                    "description": "A JSON object encoded as text using the selected tool's input schema.",
                },
                "source_quote": {"type": "string"},
            },
            "required": ["tool", "arguments", "source_quote"],
            "additionalProperties": False,
        }
    )
    compact = {**action, "anyOf": alternatives}
    return {
        **schema,
        "properties": {
            **fields,
            "action": compact,
            "remaining_actions": {
                **remaining,
                "items": {
                    **step,
                    "properties": {**step_fields, "action": compact},
                },
            },
        },
    }


def decode_policy(encoded: str) -> dict[str, object]:
    """Decode each tool argument object before validating the complete policy locally."""
    policy = structured_result(encoded, _OBJECT)
    remaining = policy.get("remaining_actions")
    steps = [policy, *remaining] if isinstance(remaining, list) else [policy]
    for step in steps:
        if isinstance(step, dict) and isinstance(action := step.get("action"), dict):
            arguments = action.get("arguments")
            if isinstance(arguments, str):
                action["arguments"] = structured_result(arguments, _OBJECT)
    return policy
