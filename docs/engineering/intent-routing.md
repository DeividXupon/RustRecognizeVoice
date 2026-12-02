# Change how Xupon chooses a tool

Use this guide when a phrase goes to the wrong feature, a follow-up loses its subject, or a new tool needs to participate in voice requests.

## Follow a request

For “check the weather in Paris and read my calendar for tomorrow,” the router can return `tools.weather` followed by `tools.calendar`. Each step quotes the part of the utterance it applies to. The backend checks the paths, their order and coverage, then offers each branch only its own functions. It validates arguments up to the first clarification before executing that part of the plan. The domain owns authorization and the effect. Calendar produces its spoken confirmation from the committed database result. [Routing contracts](../../backend/xupon/conversation/routing/contracts.py) · [Coordinator](../../backend/xupon/conversation/routing/coordinator.py)

The first classification receives the current utterance, enabled paths and up to four eligible recent records from the active session. The current utterance defines the request. Recent records help resolve its references, such as which game a follow-up is asking about. A pending step can supply its missing arguments on a later turn. Private records are scoped to the speaker. Retried turns cannot dispatch a claimed step again. [Routing state](../../backend/xupon/conversation/routing/state.py) · [Coordinator tests](../../tests/backend/routing/application/test_route_coordinator__routing.py)

When the route is `needs_context`, a second classification can also receive a session summary. Activity records when this second classification received a summary. Successful conversation, public research and weather turns can contribute topic notes. For conversation turns, public topics are scoped to the recognized speaker or to unidentified speakers in the same session. A public subject can become a heading on its own. New details extend the matching topic, and greetings or repeated details can leave it alone. The bullet list is limited to 1,350 characters, including formatting, and older details make room for new ones. The worker loads saved topics when it resumes a still-active session. The recent routing window stays in memory for that worker. [Session summary](../../backend/xupon/conversation/routing/summary.py) · [Installation storage](storage.md#conversation-and-diagnostics)

Streaming and legacy use the same coordinator. The writer receives writing history, eligible preferences for the verified speaker and the result needed for the current reply. A private interview handles passphrases before general routing. The writer has no function declarations. [Reply composition](../../backend/xupon/conversation/routing/replies.py) · [Identity tests](../../tests/backend/routing/integration/test_routed_identity.py) · [Wire-level separation tests](../../tests/backend/routing/integration/test_routed_replies.py)

### Recover unclear transcription

When initial routing leaves the request unresolved, the active intent model can propose up to two small corrections to a nonempty transcript. Recovery is available with Claude, Gemini, Kilo Gateway, Groq, OpenAI and OpenRouter. It receives the speaker's eligible recent records and session summary. It returns the edits and a route decision together. Xupon checks that each edit replaces a unique, similar word span, preserves numbers and negations, and that the resulting steps quote the corrected wording. The original transcript remains visible in the dashboard.

Recovery runs once under the same turn lease, with an eight-second budget for the correction and any tool selection. Conversation, weather and public research can proceed with a complete, validated plan. If the turn still lacks an actionable route, the writer generates a conversational reply from the original transcript and the conversation history. This route has no tools and ends any pending tool clarification for the turn. When routing identifies a tool and its selector finds a missing argument, the selector's specific question is spoken. Provider failures and private operations follow their own handling. [Recovery validation](../../backend/xupon/conversation/routing/recovery.py) · [Reply fallback](../../backend/xupon/conversation/routing/coordinator.py)

## Web search queries

With web research enabled, the router uses public reviews and ratings to answer whether a named game, product or venue is worth trying. The speaker can ask “Is Lunar Harbor any good?” directly. A request for its ratings or to “look it up” can refer to the same public subject. A question about how review scores work, a personal preference or a request to skip searching can receive a conversational reply.

The recent routing record retains public search terms that the selector copied verbatim from the request. If a search needs clarification, the selector can pair spoken choices with self-contained public queries. For example, after “For Lunar Harbor, do you want the requirements or reviews?”, “Reviews.” selects the query about reviews of Lunar Harbor. Xupon requires the complete reply to match one choice from that speaker’s pending question. It validates the selected query and dispatches it under the current turn. Other replies go through normal intent classification.

For public web research, the router builds a concise query and copies the relevant names, identifiers, numbers, places and time constraints verbatim. Xupon checks the copied terms against the part of the request being researched and includes them in the query. The router can resolve a public referent from its recent records or session summary, such as the name of a game discussed earlier. When the classifier repeats a known public title on a follow-up like “What ratings did it get?”, Xupon uses the earlier record for the title and keeps the current utterance’s quotes accurate. The search engine receives the resulting public query. The writing history stays with the writer.

Activity records a rejected function selection under intent routing. A web research entry starts when `consultar_web` is dispatched. A conversational reply can state which facts it cannot verify from the available information. The writer requires current evidence to report a service outage or lack of internet access.

Xupon uses the configured time zone to resolve relative dates in the query. The resolver recognizes common English and Brazilian Portuguese expressions for days, weeks, months and years. For example, “amanhã” on Saturday, November 28, 2026 resolves to `2026-11-29`, with Sunday supplied to the writer so it can apply the right schedule. “Ano que vem” resolves to `2027`. A week runs Monday through Sunday. Public names copied verbatim, such as “Hoje em Dia,” keep their wording. [Time zone settings](../reference/configuration.md#launcher-environment) · [Query preparation](../../backend/xupon/features/research/query.py)

## Replay protection

Within a running worker, once a newer voice turn starts, an older turn cannot execute a tool, even if its first delivery was delayed. Both pipelines use the same ordered session and turn IDs. The router retains the highest admitted sequence and the 32 most recent turn receipts. Those receipts preserve detailed outcomes for immediate retries. Older requests receive a stale-request message without claiming that the original action succeeded. A session reset or rotation also closes the previous session to late arrivals.

Old conversation snapshots and callers with opaque IDs remain supported. Since those IDs carry no order, the router checks exact membership. After 32 opaque IDs in a scope it uses a private temporary SQLite database with a 64 KiB cache target. Disk use can grow with distinct opaque IDs. It stores identifiers only. The turn database is released on session change and the session database on coordinator shutdown. Normal voice traffic generated by the current worker needs no replay database. These guarantees cover one worker lifetime.

Run `.venv/bin/python scripts/test-backend.py test_replay_window` for delayed deliveries, receipt eviction, snapshot compatibility and concurrent retries. [Replay tests](../../tests/backend/routing/application/test_replay_window.py)

## Add a capability

1. Put the operation and its ownership checks in the relevant feature. Expose it through a typed tool service. Keep provider calls in the capability’s adapter.
2. Give the tool an intent path, a description and a JSON Schema in the catalogue. Advertise the branch only when the installation can actually execute it. The selected function must belong to that branch and its arguments must validate locally. [Catalogue](../../backend/xupon/conversation/routing/catalogue.py) · [Enabled branches and preparation](../../backend/xupon/conversation/routing/steps.py) · [Tool dispatch](../../backend/xupon/conversation/tool_dispatch.py)
3. Test a complete request, a missing argument, an unrelated follow-up and a repeated turn. Check actual calls and their arguments. If the operation changes state, cover interruption after dispatch and an unconfirmed outcome.

The selected branch supplies only its own tools and clarification functions. The catalogue can export MCP tool descriptors with `name`, `description`, `inputSchema` and an optional `outputSchema`. The installed capabilities are listed in the catalogue. A future external MCP service, such as mail, needs its own integration. [MCP tool descriptors](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#tool)

## Cloud intent providers

Claude, Gemini, Kilo Gateway, Groq, OpenAI and OpenRouter use the same classification prompts and local validators. Claude reports classification and transcript repair through a single schema-bound tool. Classification uses structured JSON, and selection asks the provider for one native tool or clarification call. Xupon validates route paths, quoted utterance segments, function names and arguments before dispatch. The intent provider and model are selected independently from the reply writer. [Router factories](../../backend/xupon/bootstrap/router.py) · [Routing decisions](../../backend/xupon/conversation/routing/decisions.py)

Kilo Gateway and OpenRouter default to the free ERNIE 5.5 Flash Preview. On Kilo Gateway, the default ERNIE model is required to select a function or clarification from the chosen branch. Groq defaults to GPT-OSS 20B. Groq and OpenRouter require their own API keys. OpenRouter restricts endpoint selection to providers that accept the parameters sent for each request. The adapters localize errors for authentication, billing, request configuration, rate limits and transport failures. The dashboard records safe response fields such as HTTP status, numeric token usage and selected route or function names. [Groq structured outputs](https://console.groq.com/docs/structured-outputs) · [OpenRouter provider selection](https://openrouter.ai/docs/guides/routing/provider-selection)

## Evaluate the router

Run the offline checks from the checkout.

```sh
.venv/bin/python scripts/test-backend.py test_intent_router test_route_coordinator test_routed_identity test_routed_replies test_routing_evaluation
.venv/bin/python scripts/evaluate-routing.py --language en
```

The preview counts the fixture turns. The corpus pairs English and Portuguese versions of 16 turns across seven dialogues. The final speaker names Paris, asks an arithmetic question and then asks about the weather in “that city.” The variants receive the same reference transcript for writing history and the same synthetic, recognized speaker. The isolated router builds its own records from the outcomes of each run. Local tools record forecast and web search calls. [Dialogue corpus](../../tests/fixtures/routing-dialogues.json) · [Evaluation script](../../scripts/evaluate-routing.py)

For a live comparison, add `--live`. The script uses the configured model accounts. Choose `--language pt` for Portuguese and `--project` to override the Google project. By default it compares the combined model with isolated routing windows of zero, one, two and four records. The nonzero windows can use the summary for unresolved turns. Select `--variant 4` for the production window. Optional `--with-tts` also uses the voice account to measure time from the final text input to the first delivered audio bytes.

The report records expected and observed routes, ordered tool calls and arguments, missed or unnecessary clarifications, and errors. Failed turns stay in the accuracy denominator. For the combined model, the evidence comes from its calls, clarification signal and text. For the isolated router, the report also records classification attempts. Audio p95 includes successful turns that produced audio and gives their count.
