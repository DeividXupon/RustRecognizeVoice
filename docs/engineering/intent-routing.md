# Understand and fulfill voice requests

Use this guide when the assistant misunderstands the user's goal, chooses a tool, asks a question or tries an alternate strategy. Both voice pipelines enter the same [request orchestrator](../../backend/xupon/conversation/requests/orchestrator.py).

## Follow a request

The Context Resolver preserves the final speech transcript or typed message and returns contextualized wording, cited references, relevant excerpts and unresolved references. It can see the speaker's scoped summary and up to 25 eligible interactions. The recent window contains question and answer pairs with identifiers for the recognized speaker. Unidentified speakers can use public topic summaries scoped to their session. Typed turns use previous typed turns and pending clarifications in the active session. Voice permissions still require an eligible speaker. The code validates cited evidence and protects the original request's predicate, quantities and negation. A rejected reformulation leaves the literal request and any eligible excerpts available to subsequent stages. A prior statement supplies context for a reference. A new action requires the current request or an explicit continuation of a pending request. [Context and intent stages](../../backend/xupon/conversation/requests/semantics.py)

The optional topic label contributes to the session summary when it occurs in eligible context and fits within 80 characters. The resolver keeps valid wording and references when the topic label is missing or exceeds the summary limit. [Context validation](../../backend/xupon/conversation/requests/semantics.py)

Intent Understanding returns the goal, semantic category, explicit requirements, structured entities, constraints, preferences and implicit interpretations. The Policy Engine sees the intent and installed capabilities, decides what to do and proposes parameters. The response schema declares the fields for replies, clarifications and calls to enabled tools. Each calendar operation has its own allowed fields and requirements. Xupon checks that every action matches its decision before execution and that quoted evidence occurs verbatim in eligible input. It can ask the policy model to repair an invalid plan once before dispatch, independently of the replan count. For a request with several goals, a strategy can perform several ordered actions. It can retain unstarted actions while waiting for an indispensable detail. [Policy schema](../../backend/xupon/conversation/requests/schemas.py) · [Plan validation](../../backend/xupon/conversation/requests/planning.py)

The writer drafts from available tool evidence before the evaluator checks the draft against the original objective and requirements. The writer and evaluator receive the same eligible history. For weather forecasts they get the readings for the selected date, and the tool panel receives the full forecast. The current message supplies the corrected value for a fact the user revises in the conversation. The executor can request one corrected assessment if the evaluator returns inconsistent fields. If a direct answer or a draft backed by a successful lookup is rejected, the writer can revise once using the same evidence. Missing evidence can lead to a different strategy or a reply that explains the gap. Only an evaluated candidate or a deterministic receipt can reach text or speech output. The current request keeps its completed work and can use a new strategy when further progress is possible. The initial strategy is free of the replan count. Set the maximum of zero through three in Preferences. The request retains the setting it started with across follow-ups. A technical retry for a transient read failure has a separate limit of one. [Request loop](../../backend/xupon/conversation/requests/loop.py)

Interpret requests in context, resolve low-cost ambiguity with available evidence, and keep actions proportionate to the permission granted. [OpenAI Model Spec, October 27, 2025](https://model-spec.openai.com/2025-10-27#respect-the-letter-and-spirit-of-instructions)

A clarification adds a user turn to the same logical request. A standalone date can answer a pending date question in the keyboard session. A resumed calendar creation still requires the original instruction, and the appointment date must match the supplied date. An explicit cancellation closes the session's eligible pending request without dispatching a tool. A confirmation binds an exact action and arguments to the eligible speaker and session. The private interview handles identity verification. Passphrases, proof tokens and credentials stay outside general model calls. [Configuration](../reference/configuration.md) · [Storage and lifecycle](storage.md#request-journal)

### Recover unclear transcription

Keep the final transcript and any contextual reformulation in separate fields. When recognition is uncertain, the resolver can propose up to two small, similar-spelling changes, which the code verifies locally. A repaired transcript can support a read-only action. If the available evidence leaves an indispensable detail unresolved, the Policy Engine requests that detail. The user can then complete the request under the same identifier. [Resolver schema and validation](../../backend/xupon/conversation/requests/semantics.py)

## Web search queries

Use a public search when the speaker requests a lookup or the answer requires current external evidence. The tool receives the standalone public query with the relevant names, identifiers, numbers and constraints. Relative dates are resolved using the installation's time zone. The writer receives the evidence and the resolver's eligible excerpts. Search source links remain attached to their voice turn. [Query preparation](../../backend/xupon/features/research/query.py)

A successful network response can still lack the requested information. The evaluator can ask the Policy Engine to try a different source or refine the query. When the available evidence satisfies only part of the request, Xupon reports the supported result and its limitation.

## Replay protection

Each turn must own its current lease before selecting or dispatching actions or releasing a reply. Newer turns retire delayed work under the existing ordered session and turn identifiers. Native ordered IDs retain bounded receipts. Legacy opaque IDs keep exact replay membership. [Turn ownership](../../backend/xupon/conversation/routing/state.py)

The legacy batch worker passes the current turn's context into its reused event loop. Request and provider diagnostics therefore follow the ID of the turn that generated them. [Batch routing](../../backend/xupon/conversation/routing/batch.py)

The request journal reserves each mutating operation before the tool is invoked. A local calendar mutation can record the receipt in the same transaction as the event and reminder changes. An uncertain effect is not retried automatically. An acknowledged mutation can still be described if later response generation fails. [Action runner](../../backend/xupon/conversation/requests/actions.py)

## Add a capability

1. Put the operation, effects and ownership checks in its feature and expose typed arguments and results.
2. Describe the installed capability with a schema in the catalogue and define its effect and confirmation rules in code. The policy uses the same rules as the dispatcher. [Catalogue](../../backend/xupon/conversation/routing/catalogue.py) · [Execution rules](../../backend/xupon/conversation/requests/execution.py)
3. Test a complete request, missing information, an unrelated follow-up and a repeated turn. Cover interruption and an uncertain outcome for operations with effects.

## Cloud intent providers

Claude, Gemini, Kilo Gateway, Groq, OpenAI and OpenRouter support the same structured stage contracts. Bootstrap chooses the configured provider and fallbacks. The independently configured writer receives approved context and results. [Provider registration and diagnostics](providers.md)

## Evaluate the router

Run `make test MODULE=routing` for the request contracts and lifecycle. Run `.venv/bin/python scripts/evaluate-requests.py` for the paired English and Brazilian Portuguese behavior corpus. For packaged audio timing, run `make bench CASE=voice.turn PROFILE=smoke AUDIO=replay`. [Benchmark guide](benchmarks.md)
