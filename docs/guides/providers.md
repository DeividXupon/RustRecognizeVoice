# Configure speech and language providers

After [installing the worker](installation.md), choose the capabilities you need. The default spoken conversation uses ElevenLabs for transcription and synthesis and Google Vertex AI for intent routing and writing. Hosted services can charge the account used to access them. Local wake detection and the terminal demo can run without credentials.

Use `XUPON_SPEAKER_IDENTIFICATION_PROVIDER=none` to turn off identification independently of transcription, replies and speech output.

## Connect ElevenLabs

1. In your ElevenLabs workspace, choose a voice you can access and copy its voice ID. Enter the ID under **Services** in the web dashboard. The launcher also accepts `XUPON_TTS_VOICE_ID`. If you set that only in the launcher's `.env`, export it in the shell before running a Python setup utility directly. [Voice configuration template](../../config/tts.example.json)
2. Create a key in the same workspace. Enable **Speech to Text** for transcription and speaker identification, **Text to Speech** for spoken replies and **Voices: Read** to run the voice-access check. Restrict the key to the capabilities you use. [ElevenLabs authentication](https://elevenlabs.io/docs/api-reference/authentication)
3. From the repository root, enter the key at the hidden prompt. The utility checks access to that voice, then saves the key with mode `0600` at `api_key_file`. To check an existing key without generating audio, use the second command.

```sh
.venv/bin/python scripts/setup-elevenlabs.py
.venv/bin/python scripts/setup-elevenlabs.py --check
```

For a transcription-only installation, provide `ELEVENLABS_API_KEY` in the launcher environment or set `ELEVENLABS_API_KEY_FILE` to your private key file. The recognition adapter can use either without a voice ID. Run `bash scripts/run.sh --no-answer` and check the final transcript. On a Linux desktop include `--pipeline legacy` in launch commands. [Key lookup](../../backend/xupon/adapters/auth/elevenlabs/credentials.py)

Speaker identification is an optional additional ElevenLabs request per utterance. To enable it, register the voices in your ElevenLabs Speaker Library, then associate each ID with its local profile using the installation storage command. [Link a speaker](../engineering/storage.md#upgrade-an-installation) [Speaker settings](../../config/speakers.example.json) · [People and reminders](features.md#people-calendar-and-reminders)

## Use Sherpa-ONNX for local speaker identification

In **Services → People → Identify the speaker**, select **Sherpa-ONNX · CAM++ INT8** and save. Xupon compares each utterance with approved recordings from its [voice enrollment](features.md#people-calendar-and-reminders). Finish enrollment for anyone whose profile still lacks local recordings. The equivalent installation override is `XUPON_SPEAKER_IDENTIFICATION_PROVIDER=sherpa_onnx`.

With enrollment in place, Xupon downloads the public model, about 8.6 MB, when identification first needs it. The worker runs the model on the CPU with a local cache. The downloadable model and local inference require no API key. Audio and voice embeddings stay on the device for this capability. [CAM++ INT8 model](https://huggingface.co/Luigi/campplus-zh-en-onnx)

## Use Groq Whisper for transcription

Under **Services → Voice input**, select **Groq** and save your Groq API key under **API keys**. If you already use Groq for intent, the same key works for transcription. Whisper Large V3 receives the audio at the end of each utterance and transcribes it in your configured speech language. Use the gear on the voice input card to set a backup for API errors or quota limits. To configure Groq through the environment, set `XUPON_STT_PROVIDER=groq` and `GROQ_API_KEY`. [Groq Speech to Text](https://console.groq.com/docs/speech-to-text)

## Use UncloseAI Parakeet V3 for transcription

In the Xupon dashboard, open **Services** and select **UncloseAI (Parakeet V3)** under **Understand my speech**. You can also select it with `XUPON_STT_PROVIDER=uncloseai`. On the first start with Parakeet selected, Xupon downloads about 2.5 GB of model files into the installation's `models/` directory. Allow the model to finish loading before speaking.

The worker runs the model itself on the CPU. Once the files are cached, transcription can run offline and requires no API key. Parakeet automatically detects the spoken language, including Portuguese, and displays the transcript at the end of the utterance. [Parakeet model card](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3)

## Use Piper for local speech

In **Services → Voice output**, select **Piper · Local**, choose **Cadu**, **Edresson**, **Faber** or **Jeff** under **Piper voice**, and save. Cadu is the default. On first use, Xupon installs Piper in `.runtime/piper` and downloads the selected Brazilian Portuguese voice to `models/piper`. The first use of each voice requires internet. Cached voices run offline. On a Raspberry Pi, use a 64-bit operating system.

For a new installation, set `tts` to `piper` in `config/providers.json` and set `piper_voice` in `config/tts.json` before the first launch. The voice IDs are `pt_BR-cadu-medium`, `pt_BR-edresson-low`, `pt_BR-faber-medium` and `pt_BR-jeff-medium`. Use the dashboard to edit saved settings or set `XUPON_TTS_PROVIDER=piper` and `XUPON_PIPER_VOICE` to override them at launch.

Set `XUPON_PIPER_MODEL` to use an installed `.onnx` voice and its companion `.onnx.json`. Xupon checks for a compatible server on loopback port 5000 before starting one on an available port. Set `XUPON_PIPER_PORT` to use a specific port. An external server on that explicit port uses its loaded voice. Xupon stops the server it started when the voice worker exits. Piper synthesizes locally without an ElevenLabs key. [Piper HTTP server](https://github.com/OHF-Voice/piper1-gpl/blob/main/docs/API_HTTP.md) · [Brazilian Portuguese voice model cards](https://huggingface.co/rhasspy/piper-voices/tree/661e39caff61dcfcbbd2178a7c2dd0144b858b0e/pt/pt_BR)

## Connect Gemini on Google Cloud

**Services → API keys** shows whether Google credentials are configured. Select the Google account row to open account settings.

1. Choose a Google Cloud project with billing and Vertex AI enabled (`aiplatform.googleapis.com`). Grant the account inference access to both the routing and writing models. [Vertex AI authentication](https://cloud.google.com/vertex-ai/generative-ai/docs/start/gcp-auth)
2. Set `GOOGLE_CLOUD_PROJECT` in the launcher's environment or enter the project ID under **Google account** in the dashboard. You can select another project for a single run with `--cloud-project PROJECT_ID`. [Cloud configuration template](../../config/cloud.example.json)
3. In **Google account**, choose **Connect Google account**. If the dashboard offers to install the Google Cloud CLI, confirm the download on the Xupon host. On platforms that require manual installation, make `gcloud` available on the host's `PATH`. Open Google's authorization page, authorize with the account that has access and paste the code. Xupon saves the ADC file in `data/dashboard/google/` within the installation and refreshes tokens from that file during use. Automated deployments can explicitly select another ADC file with `GOOGLE_APPLICATION_CREDENTIALS`. [Dashboard settings](../reference/configuration.md#configure-from-a-phone-or-computer)

Run `bash scripts/run.sh --no-voice` and ask a question to test routing and writing before enabling synthesis. The intent model resolves relevant context, extracts the goal, proposes an action and evaluates the result. The independent writer prepares a candidate reply for evaluation. A simple verified calendar action can use its stored outcome as the spoken receipt. [Routing architecture](../architecture.md#intent-routing)

To select **Google Speech** for transcription, enable the Cloud Speech-to-Text API (`speech.googleapis.com`) and set `XUPON_STT_PROVIDER=google`. Both modes use the same Google credentials as Gemini. Google transcription and ElevenLabs synthesis can be selected independently. [Provider settings](../reference/configuration.md)

## Connect Kilo Gateway

Open **Services** in the dashboard and select **Kilo Gateway** under **Reply provider**. Keep the default `kilo-auto/free` or enter a model ID from the Kilo catalog. Free models allow **200 requests per hour per IP**, with or without a key. For a model that requires authentication, enter a Kilo API key. Use **Remove saved key** and save to return to anonymous access. [Kilo model catalog](https://kilo.ai/models) · [Kilo rate limits](https://kilo.ai/docs/gateway/usage-and-billing)

To route intent through Kilo, select **Kilo Gateway** under **Intent provider**. The default model is `baidu/ernie-5.5-flash-preview:free` and supports anonymous requests. Enter a Kilo key when using a paid model such as `moonshotai/kimi-k2.6`. The intent and reply models are configured independently. Private profile registration still uses Gemini on Vertex AI.

The Kilo Gateway and the provider serving a model can both apply rate limits. Xupon shows the 200-per-hour IP quota when the gateway identifies it in the response. Other HTTP 429 responses show a general rate-limit message. [Free model limits](https://kilo.ai/docs/gateway/usage-and-billing#free-model-rate-limits) · [Provider limits](https://kilo.ai/docs/getting-started/using-kilo-for-free)

When selected for intent, Kilo receives the current utterance and eligible recent routing records. When selected for writing, Kilo receives the input for writing replies, including any conversation history, relevant preferences and tool results used for that reply. Kilo's Auto Free tier may route requests to providers that log prompts and outputs. Check the selected model's terms before sending personal or confidential information. [Kilo model data handling](https://kilo.ai/docs/gateway/models-and-providers)

Use `XUPON_ROUTER_PROVIDER=kilo` and `XUPON_KILO_ROUTER_MODEL` for intent overrides. Use `XUPON_LLM_PROVIDER=kilo` and `XUPON_KILO_MODEL` for writing overrides. Both use `KILO_API_KEY` when supplied. [Environment template](../../.env.example)

## Connect Groq or OpenRouter for intent

Under **Services → Intent provider**, select **Groq** or **OpenRouter**, enter the selected provider's API key and save. Groq defaults to `openai/gpt-oss-20b` and OpenRouter defaults to `baidu/ernie-5.5-flash-preview:free`. Both defaults have free quotas and require a key. An alternate model needs JSON Schema output for the structured request stages. Set the reply writer independently under **Reply provider**. [Groq limits](https://console.groq.com/docs/rate-limits) · [OpenRouter free variants](https://openrouter.ai/docs/guides/routing/model-variants/free)

### Choose an intent or reply model

The dashboard loads model suggestions when you open **Services** or change a provider. Use the arrow beside the editable model ID to search the list. Model rows show the context window in tokens, published parameter counts where known and free-tier labels for free gateway variants. Gemini offers documented text models for both roles. When Gemini handles both roles, choose distinct models. Override the Gemini writer with `XUPON_GEMINI_MODEL`. [Gemini models](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/guides/gemini-3-5-flash) · [GPT-OSS parameter counts](https://deploymentsafety.openai.com/gpt-oss)

Kilo Gateway suggests text models for replies and requires JSON Schema and native tool support for intent suggestions. OpenRouter supplies text candidates with those capabilities, and Xupon checks their endpoints for required function calls before filling the model ID. Groq's suggestions start with documented compatible IDs. A configured key restricts those suggestions to IDs available to the account. [Kilo catalog](https://kilo.ai/docs/gateway/models-and-providers) · [OpenRouter models](https://openrouter.ai/docs/api/api-reference/models/list-all-models-and-their-properties) · [Groq Structured Outputs](https://console.groq.com/docs/structured-outputs)

For launcher overrides, choose `XUPON_ROUTER_PROVIDER=groq` with `GROQ_API_KEY`, or `XUPON_ROUTER_PROVIDER=openrouter` with `OPENROUTER_API_KEY`. Override the model with `XUPON_GROQ_ROUTER_MODEL` or `XUPON_OPENROUTER_ROUTER_MODEL`. A key supplied through the environment takes precedence over the saved key. [Environment template](../../.env.example)

## OpenAI

Under **Services**, select **OpenAI** for voice input, intent, replies, voice output or web research. You can also add OpenAI as a backup in each card's cascade. Set the model where the provider appears and enter the shared project key under **API keys**. Save the changes together. The launcher accepts `OPENAI_API_KEY` as an override for the private dashboard credential. Each role uses its own model and starts a separately billed API operation. [OpenAI project keys](https://platform.openai.com/api-keys) · [API pricing](https://developers.openai.com/api/docs/pricing)

| Service | Default model | Behavior |
| --- | --- | --- |
| Voice input | `gpt-transcribe` | Transcribes one completed 16 kHz WAV per utterance with the configured language hint. Both capture modes receive a final transcript. |
| Intent | `gpt-5.4-nano` | Resolves context, extracts goals, proposes validated decisions and evaluates results. |
| Replies | `gpt-5.4-mini` | Streams visible Responses API text using the authorized history and tool results. |
| Voice output | `gpt-realtime-2.1-mini`, voice `marin` | Reads the writer's reply via a text-only Realtime request. The streaming worker plays 24 kHz PCM and the legacy worker receives a WAV. |
| Web research | `gpt-5.4-mini` | Requires the hosted web search tool, supplies the speech country when known, and sends the cited passages and public URLs to the writer. A search without usable citations advances the cascade. |

Both OpenAI voice models translate recognized Xupon audio tags into delivery instructions for the corresponding words. In `[whispers] Keep this quiet. [normal] We can talk now.`, the whisper carries across sentences until another style or `[normal]`. A laugh, sigh or pause applies once at its position. A gesture after the final words is requested at the end of that passage. Both streaming and batch synthesis use these rules. For `[happy]` and `[feliz]`, Xupon asks for a smile in the voice and a gentle rise in pitch. The Speech API receives the words in `input` and delivery guidance in `instructions`. Repeating the same style keeps the phrase together. Streaming can start on the first sentence, then group following sentences until the delivery changes or the passage reaches its length limit. [OpenAI speech guide](https://developers.openai.com/api/docs/guides/text-to-speech)

The audio selectors also offer the older `gpt-4o-mini-transcribe` and `gpt-4o-mini-tts` endpoints while available. OpenAI lists January 6, 2027 for retirement of the mini TTS endpoint and February 26, 2027 for the older transcription model. [Transcription](https://developers.openai.com/api/docs/guides/speech-to-text) · [Speech synthesis](https://developers.openai.com/api/docs/guides/text-to-speech)

## Claude

Select **Claude** in **Services** for intent routing, text replies or web research. Each service has its own model and fallback order. Set `ANTHROPIC_API_KEY` or enter the key once under service credentials. [Anthropic API keys](https://platform.claude.com/settings/keys)

The intent stages use Haiku 5.5 by default. Xupon validates the structured output and checks each proposed tool action before dispatch. Replies use Sonnet 5.5 by default. The orchestrator evaluates the candidate before releasing it to the selected output. Each model field accepts a supported model ID. [Claude models](https://platform.claude.com/docs/en/models/overview)

Web research uses Sonnet 5.5 by default. Enable web search for your Anthropic organization. Xupon sends the public query and the configured speech country, allows one hosted search per attempt and passes public cited results to the independent writer. Incomplete or uncited responses trigger the next configured search engine. [Anthropic web search](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool)

## Optional web research

In **Services → Tools → Web research**, enable research and choose the primary search engine. Open **Fallback order** (the gear) to add or remove a backup, then save. If SearXNG is primary, its external address is on the card. If it is the backup, its address is in the cascade editor.

The research panel shows progress, the engine that provided the evidence, and its source links. A query contains only public context needed for the lookup, including exact names, places, numbers and dates resolved in the configured time zone. [Research template](../../config/research.example.json) · [Query preparation](../engineering/intent-routing.md#web-search-queries)

### Direct search

List any of `ddgs`, `searxng`, `exa`, `claude` and `openai` in `engines` in preference order. The default order is DDGS followed by SearXNG. A single engine is sufficient. The first engine to return usable public sources supplies up to ten short excerpts and links to the reply model. The panel shows the same source links. If an engine fails or yields no usable sources, Xupon tries the next entry. Each lookup starts at the primary.

For DDGS and SearXNG, if the first page contains one to nine usable sources, Xupon requests a second page within the same ten-second deadline for that engine. It keeps the first page's evidence if the second request fails or the deadline expires.

```json
{
  "enabled": true,
  "engines": ["ddgs", "searxng"],
  "searxng_url": ""
}
```

Setup installs DDGS and a pinned copy of SearXNG with its own Python environment. A blank SearXNG address uses the managed dependency. Xupon starts a subprocess when it needs that engine, sends the query over a local pipe and closes the subprocess when the lookup ends. The managed process contacts public search engines and has no listening port. The former default address `http://127.0.0.1:8080` also selects managed mode. Other addresses select an external instance with JSON search enabled. Direct search requires internet access. The reply model receives the selected excerpts. [Dependency setup](../../scripts/setup-searxng.py) · [SearXNG source and AGPL license](https://github.com/searxng/searxng/tree/d96f0ec9bbb8555bd379334a4adcbd1dc06575d5) · [SearXNG search API](https://docs.searxng.org/dev/search_api.html)

### Exa

Select **Exa** as the primary search engine and choose its **Exa search mode** on the card. For a backup, select the mode in **Fallback order**. The choice follows Exa when its position changes. Enter the Exa key in **Services → API keys** and save. An exported `EXA_API_KEY` overrides the saved key. Each attempt makes one search for up to ten results with highlights. A two-letter country in the speech language sets Exa’s regional preference, for example `BR` for `pt-BR`. A language without a country leaves the preference unset.

The research profile stores the mode as `exa_model`. Lite is the default. Auto balances quality and speed, Deep Lite expands the query, and Deep runs multi-step research. Instant, Fast and Deep Reasoning are available as legacy modes. Xupon allows 25 seconds for Deep and 60 seconds for Deep Reasoning to accommodate longer searches. The other modes use the standard ten-second deadline. The writer receives distinct public links and excerpts. A missing key, rejected request, timeout or lack of usable sources advances to the next configured engine. Cancelling the turn ends the search. [Exa Search API](https://exa.ai/docs/search/quickstart) · [Exa pricing](https://exa.ai/pricing)

## Backup providers

In **Services**, select the gear in the service card header, add its backup providers, arrange their priority and save. For example, an installed Piper voice can speak when ElevenLabs rejects a credential before playback starts. Each request begins with the primary. See [Provider cascades](../engineering/providers.md#provider-cascades) for streaming and interruption behavior.
