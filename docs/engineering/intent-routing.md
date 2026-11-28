# Change how Xupon chooses a tool

Use this guide when a phrase goes to the wrong feature, a follow-up loses its subject, or a new tool needs to participate in voice requests.

## Follow a request

For “check the weather in Paris and open Majora on my PC,” the router can return `tools.weather` followed by `home_automation.computer.games`. Each step quotes the part of the utterance it applies to. The backend checks the paths, their order and coverage, then offers each branch only its own functions. It validates arguments up to the first clarification before executing that part of the plan. The domain owns authorization and the effect. Calendar produces its spoken confirmation from the committed database result. [Routing contracts](../../backend/xupon/conversation/routing/contracts.py) · [Coordinator](../../backend/xupon/conversation/routing/coordinator.py)

The first classification gets the utterance and enabled paths. A greeting after a game launch can go straight to conversation. An unresolved phrase such as “and tomorrow?” can trigger a second classification with up to two small records from the active session. Completed steps supply facts. A pending step can supply its missing arguments on a later turn. Private records are scoped to the speaker. Retried turns cannot dispatch a claimed step again. A reset clears old references. The routing window is in memory, while the writer’s conversation history can survive a restart. [Routing state](../../backend/xupon/conversation/routing/state.py) · [Coordinator tests](../../tests/backend/routing/application/test_route_coordinator__routing.py)

Streaming and legacy use the same coordinator. The writer receives writing history, eligible preferences for the verified speaker and the result needed for the current reply. A private interview handles passphrases before general routing. The writer has no function declarations. [Reply composition](../../backend/xupon/conversation/routing/replies.py) · [Identity tests](../../tests/backend/routing/integration/test_routed_identity.py) · [Wire-level separation tests](../../tests/backend/routing/integration/test_routed_replies.py)

## Add a capability

1. Put the operation and its ownership checks in the relevant feature. Expose it through a typed tool service. Keep provider calls in the capability’s adapter.
2. Give the tool an intent path, a description and a JSON Schema in the catalogue. Advertise the branch only when the installation can actually execute it. The selected function must belong to that branch and its arguments must validate locally. [Catalogue](../../backend/xupon/conversation/routing/catalogue.py) · [Enabled branches and preparation](../../backend/xupon/conversation/routing/steps.py) · [Tool dispatch](../../backend/xupon/conversation/tool_dispatch.py)
3. Test a complete request, a missing argument, an unrelated follow-up and a repeated turn. Check actual calls and their arguments. If the operation changes state, cover interruption after dispatch and an unconfirmed outcome.

Gemini uses structured output for classification and native function calling for argument selection. The catalogue can export MCP tool descriptors with `name`, `description`, `inputSchema` and an optional `outputSchema`. The installed capabilities are listed in the catalogue. A future external MCP service, such as mail, needs its own integration. [Gemini routing adapter](../../backend/xupon/adapters/intent_routing/gemini/) · [Structured output](https://cloud.google.com/vertex-ai/generative-ai/docs/multimodal/control-generated-output) · [Function calling](https://cloud.google.com/vertex-ai/generative-ai/docs/multimodal/function-calling) · [MCP tool descriptors](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#tool)

## Evaluate the router

Run the offline checks from the checkout.

```sh
.venv/bin/python scripts/test-backend.py test_intent_router test_route_coordinator test_routed_identity test_routed_replies test_routing_evaluation
.venv/bin/python scripts/evaluate-routing.py --language en
```

The preview counts the fixture turns. The corpus pairs English and Portuguese versions of 16 turns across seven dialogues. The final speaker names Paris, asks an arithmetic question and then asks about the weather in “that city.” The variants receive the same reference transcript for writing history and the same synthetic, recognized speaker. The new router builds its own records from the outcomes of each run. Local tools record forecasts and game launches. [Dialogue corpus](../../tests/fixtures/routing-dialogues.json) · [Evaluation script](../../scripts/evaluate-routing.py)

For a live comparison, add `--live`. The script uses the configured model accounts. Choose `--language pt` for Portuguese and `--project` to override the Google project. By default it compares the previous combined model with routing windows of zero, one and two records. Select `--variant 2` for just the two-record run. Optional `--with-tts` also uses the voice account to measure time from the final text input to the first delivered audio bytes.

The report records expected and observed routes, ordered tool calls and arguments, missed or unnecessary clarifications, and errors. Failed turns stay in the accuracy denominator. For the previous model, the evidence comes from its calls, clarification signal and text. For the new model, the report also records classification attempts. Audio p95 includes successful turns that produced audio and gives their count.
