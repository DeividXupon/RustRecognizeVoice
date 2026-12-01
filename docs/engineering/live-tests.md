# Test real providers and devices

Run `make setup`, then choose a case. The listing shows the production adapter, expected behavior, evidence, timeout, required environment and reproduction command.

```sh
make test-live-list
make test-live CASE=weather.open_meteo
make test-live CASE=stt.elevenlabs
make test-live
```

The full command attempts every hosted network case once and returns failure if any required result is missing. Use an explicit selector for local-only cases. Each case gets a new process, temporary home and configuration generated from public examples. Export only credentials you intend to use for testing. Existing account credentials work if they have the required permissions. The runner does not read a personal Xupon profile or shell dotenv file. Google requires an explicitly selected ADC file. Hosted CI uses short-lived credentials.

## Network contracts

| Selector | Remote work per run | Local environment |
| --- | --- | --- |
| `stt.openai` | One final transcription of a synthetic English appointment request | `OPENAI_API_KEY` |
| `intent_routing.claude` | Classify a Lisbon forecast request and select the weather tool | `ANTHROPIC_API_KEY` |
| `llm.claude` | Stream a reply naming a fictional station from supplied evidence | `ANTHROPIC_API_KEY` |
| `research.claude` | Run one hosted web search and verify a cited public source | `ANTHROPIC_API_KEY` |
| `intent_routing.openai` | Classify a Lisbon forecast request and select the weather tool | `OPENAI_API_KEY` |
| `llm.openai` | Stream a reply that identifies a fictional station from supplied evidence | `OPENAI_API_KEY` |
| `tts.openai` | Request a whispered sentence in both modes and verify non-silent 24 kHz streaming PCM and batch WAV | `OPENAI_API_KEY`, optional `XUPON_OPENAI_TTS_MODEL` to select the speech model |
| `research.openai` | Run hosted web search for Python documentation and require a public citation | `OPENAI_API_KEY` |
| `stt.elevenlabs` | One realtime transcription of the public synthetic appointment request | `ELEVENLABS_API_KEY` |
| `stt.groq` | One final transcription of the synthetic English command with Whisper Large V3 | `GROQ_API_KEY` |
| `stt.google` | One streaming transcription of the same English PCM | `GOOGLE_CLOUD_PROJECT`, `GOOGLE_APPLICATION_CREDENTIALS` |
| `tts.elevenlabs` | One short utterance in the selected voice, validated as non-silent mono 24 kHz PCM16 WAV | `ELEVENLABS_API_KEY`, `XUPON_TTS_VOICE_ID` |
| `speaker_identification.elevenlabs` | One Scribe speaker-library request. The synthetic speaker must be unknown | `ELEVENLABS_API_KEY`, `XUPON_LIVE_SPEAKER_ID` for a different enrolled test voice |
| `intent_routing.gemini` | One classification and one schema-validated tool selection for Lisbon. No tool dispatch | Google project and ADC as above |
| `intent_routing.kilo` | Local classification and one schema-validated tool selection for Lisbon using the default ERNIE router | Public free model |
| `intent_routing.groq` | One classification and one schema-validated tool selection for Lisbon using the configured Groq adapter | `GROQ_API_KEY` |
| `intent_routing.openrouter` | One classification and one schema-validated tool selection for Lisbon using the configured OpenRouter adapter | `OPENROUTER_API_KEY` |
| `llm.gemini` | One streamed answer naming the fictional station supplied as evidence | Google project and ADC as above |
| `llm.kilo` | One streamed answer naming the fictional station supplied as evidence | Public free model |
| `weather.open_meteo` | Geocoding and a forecast for Lisbon with a dated metric temperature | Public |
| `holidays.brasilapi` | One holiday list for 2024 containing Christmas | Public |
| `notifications.ntfy` | Schedule one synthetic message five minutes ahead and cancel its unique sequence, including after a failed acknowledgement | `XUPON_LIVE_NTFY_TOPIC` on ntfy.sh, starting with `xupon-live-` plus 8–64 letters, digits, underscores or hyphens |

Use a dedicated ntfy topic without household subscribers. If cancellation fails after remote acceptance, the synthetic message can arrive. Speech uploads use only the repository's synthetic PCM. Paid services may charge for these requests. Configure budgets or quotas with the providers.

The read-only Open-Meteo probe retries once after three seconds on a network error, timeout, rate limit or transient server error. A failed retry or invalid forecast fails the check. All other network probes make one attempt.

The deterministic offline tests still cover malformed replies, timeouts, cancellation, duplicate actions and simulated devices. Real API assertions check observable meaning and format. Model wording and current weather can vary. [Offline test selection](testing.md)

### Intent provider contracts

These explicit probes send a synthetic weather question and validate that the router selects the weather tool with Lisbon as the location. The probe ends at tool selection. Kilo uses anonymous access. Export the corresponding API key for Claude, Groq, OpenAI or OpenRouter. The probes use each adapter's default model. Run them individually from the checkout.

```sh
make test-live CASE=intent_routing.kilo
make test-live CASE=intent_routing.groq
make test-live CASE=intent_routing.openrouter
make test-live CASE=intent_routing.openai
make test-live CASE=intent_routing.claude
```

### Direct research contracts

The research probes query public information about Python through the production adapters and require relevant excerpts and sources. Run them from the intended user's network. DDGS and managed SearXNG require no account. To exercise an external SearXNG endpoint, set `XUPON_LIVE_SEARXNG_URL`. The Exa probe requires an exported `EXA_API_KEY` and makes one billable Lite request. [Direct search setup](../guides/providers.md#direct-search)

```sh
make test-live CASE=research.ddgs
make test-live CASE=research.searxng
make test-live CASE=research.exa
make test-live CASE=research.openai
make test-live CASE=research.claude
```

## GitHub configuration

The [live workflow](../../.github/workflows/live.yml) checks providers on every push to main, including merges. Each network case has an independent job, so one provider failure leaves the others running. Pull requests from branches in the same repository also run public probes when they change the live workflow or runner. Fork pull requests and local hooks use the offline tests. Only pushes to main can run cases that require repository credentials.

Configure the following under **Settings → Secrets and variables → Actions** in your repository.

| Kind | Names | Purpose |
| --- | --- | --- |
| Secrets | `XUPON_LIVE_ELEVENLABS_KEY`, `XUPON_LIVE_VOICE_ID`, `XUPON_LIVE_SPEAKER_ID` | API access, synthesis voice and enrolled test speaker |
| Secrets | `XUPON_LIVE_NTFY_TOPIC` | Dedicated ntfy topic |
| Variables | `XUPON_LIVE_GOOGLE_PROJECT`, `XUPON_LIVE_GOOGLE_WIF_PROVIDER`, `XUPON_LIVE_GOOGLE_SERVICE_ACCOUNT` | Project ID, full Workload Identity Federation provider resource name and service-account email |

Enable Speech-to-Text and Vertex AI on the test project. Give the service account access to streaming recognition and model inference. Grant the federated GitHub identity the right to impersonate that service account. Restrict the cloud trust condition to your repository and `refs/heads/main`. Only Google cases request the GitHub ID token. [Google authentication action](https://github.com/google-github-actions/auth)

Hosted preflight reports a case as `skipped` when any of its required repository settings are missing. Its GitHub summary and artifact list the names of those settings. Public probes and configured cases run automatically. Installation, identity federation and configured probe failures fail the workflow. Local commands require the listed inputs and fail if any are missing.

Each runner writes `logs/tests/live/<run>/summary.json` with selector, stage, elapsed seconds, outcome and reproduction command. The child returns a fixed exit code. Provider messages, response bodies, tokens, private IDs, audio and transcripts stay out of the report. Hosted runs publish the report for seven days. Installation or identity federation failures are marked as `ci_setup` when the checkout is available. Inspect the failed GitHub setup step to locate the prerequisite. Run the listed command with the required inputs to obtain provider evidence.

## Self-hosted speech contracts

Run `make test-live CASE=stt.uncloseai` to transcribe the public synthetic appointment request with the local Parakeet V3 model. The probe shares the public, pinned model cache in the checkout's `models/` directory. Xupon downloads the weights automatically on a cold cache. Inference runs entirely within the probe process. [Parakeet setup](../guides/providers.md#use-uncloseai-parakeet-v3-for-transcription)

Run `make test-live CASE=speaker_identification.sherpa_onnx` to download the pinned CAM++ INT8 weights and exercise local enrollment, matching on held-out recordings and rejection of an unenrolled voice. The probe fetches public Sherpa-ONNX test WAVs and uses a disposable profile database. [Test recordings](https://github.com/csukuangfj/sr-data/tree/92b4978ba6b4358e95be385e51e86ece86524d33) · [Local speaker setup](../guides/providers.md#use-sherpa-onnx-for-local-speaker-identification)

With a Piper server running on loopback and a pt-BR voice loaded, run `make test-live CASE=tts.piper`. The probe uses a public phrase and checks for non-silent audio in both production modes. Export `XUPON_PIPER_PORT` when using a port other than 5000. [Start Piper](../guides/providers.md#use-piper-for-local-speech)

## Hardware contracts

Physical trials run on the selected machine with its installed device configuration. Choose one case explicitly. To find PortAudio IDs, run `.venv/bin/python -m sounddevice`. Speak during input tests. Audio is sampled in memory for two seconds. For the speaker trial, the operator confirms what they heard.

```sh
make test-hardware CASE=audio.microphone DEVICE=2
make test-hardware CASE=audio.speaker DEVICE=5
make test-hardware CASE=audio.windows_host DEVICE=default
make test-hardware CASE=voice.pi DEVICE=default
```

The Windows host uses its configured WASAPI input. The Pi case runs the existing physical `voice.turn` benchmark directly on a Pi 3 B+ with its default microphone and speaker. Prepare the benchmark build and audio placement first. These commands run locally and never initiate SSH. [Benchmark setup and acoustic replay](benchmarks.md#replay-and-physical-audio)

## Register an adapter

Add a catalog entry and a typed probe that exercises the production boundary with a public fixture. Document Given, When, Then and a versioned source in the probe. Record its account, minimum environment and wall-clock budget. Extend the workflow's credential mapping when a hosted case needs credentials for a new account. A probe marked `local_only` runs by explicit selector. If the adapter needs local hardware or already has a real offline model test, register its concrete coverage in the same catalog. Run `make test-catalog` to detect uncovered adapter directories and broken behavior references. [Live catalog](../../scripts/livekit/catalog.py)
