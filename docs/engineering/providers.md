# Replace a speech or language provider

Choose the contract for the capability you want to change. The feature owns the interface. The provider directory owns credentials, wire formats and vendor errors. The [startup factories](../../backend/xupon/bootstrap/providers.py) connect the two.

| Capability | Contract | Current implementation |
| --- | --- | --- |
| Speech to text | [SpeechRecognizer and RecognitionStream](../../backend/xupon/voice_interaction/speech_input/ports.py) | [ElevenLabs, Google, Groq, OpenAI or UncloseAI](../../backend/xupon/adapters/stt/) |
| Speaker identification | [SpeakerRecognizer](../../backend/xupon/features/people/identification.py) | [ElevenLabs](../../backend/xupon/adapters/speaker_identification/elevenlabs/), [Sherpa-ONNX](../../backend/xupon/adapters/speaker_identification/sherpa_onnx/) or `none` |
| Context resolution, intent understanding, policy proposals and evaluation | [StructuredModel](../../backend/xupon/conversation/routing/contracts.py) | [Claude, Gemini, Kilo Gateway, Groq, OpenAI and OpenRouter](../../backend/xupon/adapters/intent_routing/) |
| Reply text | [TextWriter](../../backend/xupon/conversation/routing/replies.py) | [Claude, Gemini, Kilo Gateway or OpenAI](../../backend/xupon/adapters/llm/) |
| Web research | [Research](../../backend/xupon/conversation/tools.py) | [DDGS, SearXNG, Exa, Claude and OpenAI](../../backend/xupon/adapters/research/) |
| Text to speech | [SpeechSynthesizer and BatchSpeechSynthesizer](../../backend/xupon/voice_interaction/speech_output/ports.py) | [ElevenLabs, Piper or OpenAI](../../backend/xupon/adapters/tts/) |

## Provider cascades

Under **Services**, each capability has a primary and an optional ordered list of backup adapters. Every operation begins at the primary. A failed provider initialization, credential check or API operation advances to the next configured adapter. The last failure reaches the caller. Each provider retains its own model, credentials and diagnostics.

A streaming writer or synthesizer can switch until its first text or audio delta is delivered to the caller. After that point a failure ends the stream to prevent duplicate output. Batch speech retries the whole reply before playback. Speech recognition retains up to one capture (30 seconds of mono PCM16) and replays it on error. Cancellation discards the pending operation. An unknown speaker or an empty final transcript is a valid result. The configured intent model can fall back independently for each structured operation. Tool execution stays outside the cascade.

The providers profile stores ordered JSON arrays under `tts_fallbacks`, `stt_fallbacks`, `speaker_identification_fallbacks`, `router_fallbacks` and `llm_fallbacks`. Missing provider fallback lists default to empty. Web research stores its primary and backups together in the research profile’s `engines` array, which defaults to `["ddgs", "searxng"]`. Each new operation starts at the effective primary, including after a successful fallback.

## Replace ElevenLabs speech output

1. Add an implementation under `backend/xupon/adapters/tts/<provider>/`. The streaming adapter takes an async sequence of text, yields mono PCM16 at 24 kHz and closes its client on shutdown. The batch adapter accepts text and a cancellation event, and returns a WAV for legacy playback. Honor cancellation before publishing further audio. The output and playback code handles device selection.
2. Register the streaming and batch factories under the new provider name in `Providers.from_config()`. Construct clients only for enabled capabilities. Credentials shared by multiple adapters belong in `adapters/auth/<provider>/`. Keep vendor voice IDs and parsing inside the adapter. [Factory registry](../../backend/xupon/bootstrap/providers.py) · [Audio output](../../backend/xupon/voice_interaction/speech_output/synthesis.py)
3. Document the settings in the public provider guide and supply placeholders for any required configuration. Set `XUPON_TTS_PROVIDER` to the registered name to exercise it. STT and speaker identification have separate configuration. [Installation settings](../reference/configuration.md) · [Set up providers](../guides/providers.md)
4. Use a synthetic voice and a recorded reply in the contract tests. Assert that replacing TTS alone preserves the recognizer and writer. For streaming, verify that an interrupted turn stops producing audio and that a blocked consumer cannot grow the queue indefinitely. Exercise the legacy batch path too. [Provider contracts](../../tests/contracts/providers/test_provider_contracts.py) · [Streaming backpressure](../../tests/backend/adapters/tts/elevenlabs/test_streaming_backpressure.py) · [Batch voice tests](../../tests/backend/adapters/tts/elevenlabs/test_tts__api.py)

```sh
.venv/bin/python scripts/test-backend.py test_provider_contracts test_provider_dependencies test_streaming_backpressure test_tts
```

### Local Piper synthesis

Choose **Piper** under **Services → Voice output → Voice model**. The selection saves `providers.tts` independently of STT, reply writing and speaker identification. Choosing Eleven v3 or v4 selects ElevenLabs and saves its model in the same revision. An explicit `XUPON_TTS_PROVIDER` locks the provider selection while retaining the model choices available for that provider.

The worker provisions Piper's isolated environment on first use and downloads the selected catalog voice from a pinned revision. The model is published after checksum verification. A per-installation lock serializes preparation, and a failed attempt can be retried. A complete installation runs offline. The terminal reports preparation before the first microphone frame when Piper is the only synthesizer. In a cascade, preparation occurs when the cascade first requests Piper.

The dashboard saves the catalog ID in `tts.piper_voice`. `XUPON_PIPER_VOICE` overrides the ID, and `XUPON_PIPER_MODEL` takes precedence with a path to a preinstalled voice. Without a fixed port, the worker reuses a compatible instance on loopback port 5000 or starts Piper on an available loopback port. `XUPON_PIPER_PORT` selects a fixed endpoint, where an existing Piper instance keeps its loaded voice. Worker shutdown and settings revisions close the lifetime pipe to an owned server. [Setup](../guides/providers.md#use-piper-for-local-speech)

Both modes discard performance directions and synthesize bounded text segments. Streaming starts when the first sentence is available and requests the next segment only after the consumer takes the current PCM. Legacy assembles a complete WAV. Both convert the voice's native mono PCM16 to 24 kHz. Invalid or incomplete audio is rejected. Interruption discards pending audio and skips unsent segments. A segment already submitted can finish on the Piper server. [Offline adapter tests](../../tests/backend/adapters/tts/piper/test_piper.py)

## Replace the speaker identifier

Select speaker identification independently of transcription with `speaker_identification` in `providers.json` or its environment override `XUPON_SPEAKER_IDENTIFICATION_PROVIDER`. Both worker modes use the same factory. Existing installations default to ElevenLabs and retain their enrollment settings. Selecting `none` skips the identifier and its worker entirely. Register a replacement factory under its own name and implement `SpeakerRecognizer.identify` with the existing PCM, cancellation and result contract.

### Sherpa-ONNX CAM++ INT8

Select `sherpa_onnx` to use approved enrollment WAVs from the local people store. The first usable speaker check with enrollment downloads the pinned 8.6 MB weights to `models/sherpa-onnx-campplus-int8/`. Xupon verifies the SHA-256 before loading the weights. A complete cache runs offline. The speaker worker runs the CPU encoder and keeps enrollment vectors in memory. A later request rechecks the approved files, invalidates changed recordings and drops removed ones. [Sherpa-ONNX bindings](https://github.com/k2-fsa/sherpa-onnx/blob/v2.0.3/sherpa-onnx/python/csrc/speaker-embedding-extractor.cc) · [CAM++ INT8 model](https://huggingface.co/Luigi/campplus-zh-en-onnx)

The encoder accepts a voiced clip of at least one second and uses its first five seconds to bound CPU work. The adapter averages normalized embeddings from each profile's approved WAVs. A known voice requires at least 0.65 cosine similarity and a lead of at least 0.10 over the next profile. The public held-out recordings exercise same-speaker matches and rejection of an unenrolled speaker with these settings. Short or near-silent input leaves identification idle. Ambiguous matches stay unknown. A recognized local voice resolves to the current profile through its stable ID. A superseded turn discards the result when active inference finishes.

## Change the recognizer, writer or router

Use provider-neutral prompts and errors for shared conversation rules. Only the adapter that can identify the failing service should name it in a diagnostic.

A recognizer opens a session, accepts ordered PCM and emits partial, endpoint, final or error events through the recognition callback. The capture code owns wake and end-of-turn policy. [Transcription](../../backend/xupon/voice_interaction/speech_input/transcription.py) · [Recognition tests](../../tests/backend/voice/application/test_transcription__endpoints.py)

Compose a replacement writer with the shared request orchestrator. The writer streams candidate text and closes its transport. The orchestrator evaluates the candidate before releasing it for display and synthesis. Registration has a separate structured-reply interface. To add an intent provider, implement the structured completion contract and register a factory at bootstrap. Each operation takes an instruction, bounded evidence and its own JSON schema. Validate the output locally and record only sanitized diagnostics and provider-reported numeric usage. The intent model and writer are configured independently. [Writer composition](../../backend/xupon/bootstrap/routed_replies.py) · [Model factories](../../backend/xupon/bootstrap/router.py) · [Structured adapter tests](../../tests/backend/adapters/intent_routing/test_structured_model.py)

Gemini and Claude policy calls use a compact response schema with tool arguments encoded as a JSON string. Claude returns the policy through the Messages JSON output format. Each model also receives the installed tool catalogue with its action-specific fields. The adapters decode arguments and validate length, list limits and operation-specific fields using the full local schema. The dispatcher checks the same action, ownership and confirmation rules for every provider. [Policy schema projection](../../backend/xupon/adapters/intent_routing/_structured_outputs/policy_schema.py) · [Intent routing](intent-routing.md) · [Claude structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)

### Provider failure diagnostics

Every failed provider call preserves the error JSON or text returned by the service. Read streaming error bodies before leaving the response context and carry them on `ProviderFailure`. Use `read_error_response` for async HTTP, `read_sync_error_response` for blocking HTTP, and `payload_details` for error frames or messages. Attach the same details to recognition error callbacks. When no body is available, retain the available transport or application reason. Mask credentials and preserve the original cause when translating exceptions. The activity log stores this evidence separately from the localized message shown to the user. [Shared diagnostic helpers](../../backend/xupon/storage/provider_details.py) · [Installation storage](storage.md#conversation-and-diagnostics)

### Groq Whisper Large V3

Select `groq` for STT in either pipeline or add it to `stt_fallbacks`. The worker buffers ordered mono 16 kHz PCM16 until the local endpoint, then sends one WAV to Groq's transcription API with `whisper-large-v3` and the base speech language. It publishes a single final transcript. A missing key, failed transport, rejected request or malformed transcript counts as a failed attempt. The next configured recognizer receives the captured audio. Groq STT and intent routing share the same saved API key or `GROQ_API_KEY` override. [Groq Speech to Text](https://console.groq.com/docs/speech-to-text)

### UncloseAI Parakeet V3

Select `uncloseai` for STT in either pipeline. The voice worker prepares the pinned Parakeet V3 ONNX weights during startup and stores them in the installation's `models/` directory. A complete cache starts offline. The recognizer buffers up to 30 seconds of ordered mono 16 kHz PCM16. At capture completion it converts the audio to float samples and runs the local CPU model on its inference thread. Cancelling discards queued work and suppresses a running inference's result. An inference already executing can finish. [ONNX model revision](https://huggingface.co/istupakov/parakeet-tdt-0.6b-v3-onnx/tree/8f23f0c03c8761650bdb5b40aaf3e40d2c15f1ce) · [ONNX ASR](https://github.com/istupakov/onnx-asr)

Parakeet supplies text after capture ends. The recognizer declares `provides_partials = False`, so streaming mode uses Smart Turn and local silence without waiting for text. Legacy mode uses its local silence endpoint. [Voice interaction](voice-interaction.md#from-wake-to-a-final-transcript)
