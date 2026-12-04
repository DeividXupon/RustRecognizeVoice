# Installation settings

Run `python3 scripts/setup-config.py` to create missing local profiles from the public `config/*.example.json` templates. Setup preserves existing files. The first start imports the local profiles into SQLite. Use the web dashboard to edit the active installation settings. The defaults below describe a **fresh installation**. An installation with an older Portuguese voice profile can inherit Portuguese regional settings during setup. [Configuration initializer](../../scripts/setup-config.py)

## Launcher environment

To set overrides, copy `.env.example` to `.env` at the installation root and enable the entries you want. Use one literal `KEY=value` per line. Blank lines, full-line comments and quoted values are supported. A variable already set in the process environment takes precedence over `.env`. Direct Python utilities read the environment of the shell that starts them. [Environment template](../../.env.example)

| Setting | Fresh default | Meaning |
| --- | --- | --- |
| `XUPON_UI_LANGUAGE` | `en` | Dashboard locale. Choose English or `pt-BR`. |
| `XUPON_SPEECH_LANGUAGE` | `en-US` | Language tag for recognition and spoken replies. Independent of UI language. |
| `XUPON_TIMEZONE` | `auto` | Time zone for calendar, reminders and relative dates in web searches. Accepts an IANA name such as `Europe/London`. Automatic detection falls back to UTC. |
| `XUPON_WEATHER_LOCATION`, `XUPON_UNITS` | empty, `metric` | City used when a forecast omits a place, and weather display units. `imperial` is also supported. |
| `XUPON_HOLIDAY_REGION` | empty | Optional holiday calendar. `BR` selects Brazilian national holidays. |
| `XUPON_STT_PROVIDER` | `elevenlabs` | Speech recognition. Choose `openai`, `groq`, `google` or use `uncloseai` for [local Parakeet V3](../guides/providers.md#use-uncloseai-parakeet-v3-for-transcription). |
| `XUPON_SPEAKER_IDENTIFICATION_PROVIDER` | `elevenlabs` | Speaker identity in both pipelines. Choose `sherpa_onnx` for [local CAM++ INT8 matching](../guides/providers.md#use-sherpa-onnx-for-local-speaker-identification), or `none` to skip identification. |
| `XUPON_LLM_PROVIDER` | `gemini` | Reply writer. Other providers are `claude`, `kilo` and `openai`. |
| `XUPON_GEMINI_MODEL` | `gemini-3.1-flash-lite` | Gemini reply model. Choose a distinct `XUPON_ROUTER_MODEL` if Gemini also routes intent. |
| `XUPON_KILO_MODEL`, `KILO_API_KEY` | `kilo-auto/free`, unset | Kilo model ID and optional API key. The key overrides the saved dashboard credential. |
| `XUPON_ROUTER_PROVIDER`, `XUPON_ROUTER_MODEL` | `gemini`, `gemini-3.5-flash-lite` | Intent provider and the Vertex model used when Gemini is selected. Other providers are `claude`, `kilo`, `groq`, `openrouter` and `openai`. |
| `XUPON_KILO_ROUTER_MODEL` | `baidu/ernie-5.5-flash-preview:free` | Kilo intent model. It needs structured output and function calling. |
| `XUPON_GROQ_ROUTER_MODEL`, `GROQ_API_KEY` | `openai/gpt-oss-20b`, unset | Groq intent model and API key. An environment key overrides the dashboard key. |
| `XUPON_OPENROUTER_ROUTER_MODEL`, `OPENROUTER_API_KEY` | `baidu/ernie-5.5-flash-preview:free`, unset | OpenRouter intent model and API key. An environment key overrides the dashboard key. |
| `XUPON_TTS_PROVIDER` | `elevenlabs` | Synthesis provider. Choose `openai` for OpenAI speech or `piper` for a [local Piper server](../guides/providers.md#use-piper-for-local-speech). |
| `XUPON_TTS_VOICE_ID` | empty | ElevenLabs voice ID for spoken replies. Piper uses the model selected on its server. |
| `XUPON_PIPER_PORT` | automatic | Fixed Piper port on `127.0.0.1`. Automatic mode checks port 5000 for a compatible server before choosing an available port. |
| `XUPON_PIPER_VOICE` | `pt_BR-cadu-medium` | Overrides the [Piper voice](../guides/providers.md#use-piper-for-local-speech) selected in settings. |
| `XUPON_PIPER_MODEL` | unset | Overrides the catalog with an installed Piper model and companion metadata. Relative paths use the installation root. |
| `GOOGLE_CLOUD_PROJECT` | project saved in the dashboard or `config/cloud.json` | Google inference project. An explicit `--cloud-project` takes precedence. |
| `GOOGLE_APPLICATION_CREDENTIALS` | `data/dashboard/google/application_default_credentials.json` within the installation | Explicit ADC file for Google providers. |
| `ELEVENLABS_API_KEY`, `ELEVENLABS_API_KEY_FILE` | key file from TTS configuration | Provide either a key or its file path. An explicit key takes precedence. |
| `ANTHROPIC_API_KEY` | key saved under **Services → API keys** | Shared by Claude routing, replies and web research. |
| `XUPON_CLAUDE_ROUTER_MODEL`, `XUPON_CLAUDE_MODEL` | `claude-haiku-5-5`, `claude-sonnet-5-5` | Claude intent and reply model overrides. |
| `OPENAI_API_KEY` | key saved under **Services → API keys** | Shared by all five OpenAI services. |
| `XUPON_OPENAI_STT_MODEL`, `XUPON_OPENAI_TTS_MODEL`, `XUPON_OPENAI_VOICE` | `gpt-transcribe`, `gpt-realtime-2.1-mini`, `marin` | Transcription model, speech synthesis model and voice. |
| `XUPON_OPENAI_ROUTER_MODEL`, `XUPON_OPENAI_MODEL` | `gpt-5.4-nano`, `gpt-5.4-mini` | Intent and reply models, respectively. |
| `EXA_API_KEY` | key saved under **Services → API keys** | Overrides the private dashboard key when Exa is selected for web research. |
| `XUPON_ROOT` | discovered installation directory | Export this in the shell when locating a separate installation before launch. |
| `XUPON_CONFIG_DIR` | `config` in the installation | Selects the regional and provider preference scope and its initial import directory. |

## Configuration files

| Configuration | What belongs there |
| --- | --- |
| [Regional template](../../config/regional.example.json) and [provider template](../../config/providers.example.json) | Persistent alternatives to the regional and provider-selection environment settings. |
| [Cloud template](../../config/cloud.example.json) and [voice template](../../config/tts.example.json) | Project ID, voice ID, synthesis model, stability, base direction and key-file location. |
| [Speakers template](../../config/speakers.example.json) | ElevenLabs identification settings and allowed Speaker Library IDs. |
| [Research template](../../config/research.example.json) | Opt-in switch, search engine order, SearXNG base URL, Exa search mode (`exa_model`, default `lite`), Claude web search model (`claude_search_model`, default `claude-sonnet-5-5`) and OpenAI web search model (`openai_search_model`, default `gpt-5.4-mini`). |
| [Audio template](../../config/audio.example.json) | Optional output selection for the legacy Windows player. The streaming host follows the Windows defaults. |
| [Personality template](../../config/personality.example.json) | Initial profile selection and saved reply instructions. An empty `active_id` uses the standard style. |
| [Pipeline settings](../../config/pipeline.json) | Defaults for follow-up, hesitation, context lifetime, request replanning and playback buffering. |
| [Audio cue profiles](../engineering/frontend-worker.md#local-web-dashboard) | Bundled and local profiles for the audio cues played during assistant interactions. |

Set **Maximum replans** in Preferences to an integer from 0 through 3. The default is 3. The initial attempt is available at every setting, so a limit of 3 allows one initial attempt and up to three changes of approach. Each request keeps the limit it started with.

## Local files

| Location | Contents |
| --- | --- |
| `models/` | Shared ONNX assets and the selected wake classifier. |
| `data/people/` | Enrollment audio files. |
| `data/xupon.sqlite3` | Settings, household profiles, calendar, reminders, active context, sources and diagnostics. [Installation storage](../engineering/storage.md) |
| `data/waiting-audio/`, `data/system-audio/` | Generated WAVs and manifests for prerecorded feedback. |
| `logs/` | Worker and native host diagnostics, per-turn timing records and any locally produced benchmark reports. |

Household profiles, recordings, credentials and generated artifacts belong to the installation. Share configuration shapes from the public templates. [Provider setup](../guides/providers.md) · [What is sent to each service](../guides/features.md#where-your-data-goes)

## Configure from a phone or computer

Start Xupon and open the HTTP address shown in the terminal footer on a device on the same trusted network. Every device on the connected private IPv4 subnet can read the conversation and edit settings. HTTP carries new credentials over this network. Use a trusted household network and keep port 8765 inside it.

Open **Services** to enter an ElevenLabs key and voice ID, choose a transcription service or configure the reply provider. Under **Google account**, the **Account connection** panel shows the connection status. Choose **Connect Google account**. If prompted, confirm installation of the Google Cloud CLI on the assistant host. Open Google's consent page in a new tab and paste the returned code into the dashboard. Choose **Reconnect account** to renew authorization. In **Google Cloud project**, select a project available to the connected account and choose **Save and apply**. You can also enter the project ID manually. You can edit the project independently of the account connection.

Open **Preferences** to set the dashboard and spoken languages independently. **Region and units** contains the time zone, holiday country, weather city and measurement system. **Conversation memory** sets the initial lifetime in minutes and the window renewed by each follow-up question. **Save and apply** saves the edited fields together and waits for the current interaction to finish before applying them. **Discard changes** restores the saved values. A locked field shows an active launcher or environment override. Expand **Settings changes** to review past saves and their status.

Linux clients use the host's LAN IPv4 address. With WSL's default NAT the displayed address can be private to the Windows host. Use mirrored networking on a supported Windows/WSL installation and allow inbound TCP 8765 from the local subnet through the Windows and Hyper-V firewalls. Choose the mirrored LAN interface address if the machine has multiple adapters. [WSL networking](https://learn.microsoft.com/windows/wsl/networking)

## Personality profiles

Open **Personality** in the dashboard. **Default (English)** and **Default (Português)** provide the same style in two languages. New installations select the version that matches the configured speech catalog and start with an empty personal profile list. The default style speaks calmly and directly, leads with the useful answer, and adds detail when it helps. Spoken replies use short sentences, natural pauses, and restrained expression. Selecting a profile changes the reply instructions. The answer language follows the configured speech language. [OpenAI Realtime prompting guide](https://developers.openai.com/api/docs/guides/voice-prompting) · [Google conversation language guidelines](https://developers.google.com/assistant/conversation-design/language) · [Gemini Live speech design](https://blog.google/products-and-platforms/products/gemini/gemini-live-audio-updates/)

Choose either factory profile under **Profile to view or edit** to read its reply and voice instructions. Choose **New profile**, enter a name and the text that should guide the replies, and select **Save profile**. Voice directions are optional. Saving a new profile leaves the active selection in place. Choose its name under **Active profile** to use it. A change to the active personality takes effect after the current interaction finishes.

For an initial file-based configuration, use `config/personality.json`. The `profiles` object maps stable IDs to objects with string fields `name`, `text` and `voice`. Set `active_id` to a saved ID, `builtin:en` for the English factory profile or `builtin:pt-BR` for Portuguese. An empty selection or missing local profile uses the factory profile for the speech catalog. The installation imports the file into SQLite on startup. Git ignores the file and the database. Use the dashboard for subsequent edits.
