# Installation settings

Run `python3 scripts/setup-config.py` to create missing local profiles from the public `config/*.example.json` templates. Setup preserves existing files. Edit the generated profiles and restart the application. The defaults below describe a **fresh installation**. An installation with an older Portuguese voice profile can inherit Portuguese regional settings during setup. [Configuration initializer](../../scripts/setup-config.py)

## Launcher environment

To set overrides, copy `.env.example` to `.env` at the installation root and enable the entries you want. Use one literal `KEY=value` per line. Blank lines, full-line comments and quoted values are supported. A variable already set in the process environment takes precedence over `.env`. Direct Python utilities read the environment of the shell that starts them. [Environment template](../../.env.example)

| Setting | Fresh default | Meaning |
| --- | --- | --- |
| `XUPON_UI_LANGUAGE` | `en` | Dashboard locale. Choose English or `pt-BR`. |
| `XUPON_SPEECH_LANGUAGE` | `en-US` | Language tag for recognition and spoken replies. Independent of UI language. |
| `XUPON_TIMEZONE` | `auto` | Time zone for calendar and reminders. Accepts an IANA name such as `Europe/London`. Automatic detection falls back to UTC. |
| `XUPON_WEATHER_LOCATION`, `XUPON_UNITS` | empty, `metric` | City used when a forecast omits a place, and weather display units. `imperial` is also supported. |
| `XUPON_HOLIDAY_REGION` | empty | Optional holiday calendar. `BR` selects Brazilian national holidays. |
| `XUPON_STT_PROVIDER` | `elevenlabs` | Speech recognition. `google` is also available. |
| `XUPON_SPEAKER_IDENTIFICATION_PROVIDER` | `elevenlabs` | Speaker identity in both pipelines. Choose `none` to skip identification while keeping transcription. |
| `XUPON_LLM_PROVIDER` | `gemini` | Reply writer. The current Gemini adapter uses `gemini-3.1-flash-lite`. |
| `XUPON_ROUTER_PROVIDER`, `XUPON_ROUTER_MODEL` | `gemini`, `gemini-3.5-flash-lite` | Independent model for intent decisions. It needs access to structured output and function calling. |
| `XUPON_TTS_PROVIDER`, `XUPON_TTS_VOICE_ID` | `elevenlabs`, empty | Synthesis provider and your chosen voice. Supply a voice ID for spoken replies. |
| `GOOGLE_CLOUD_PROJECT` | project in local configuration or active gcloud project | Google inference project. An explicit `--cloud-project` takes precedence. |
| `ELEVENLABS_API_KEY`, `ELEVENLABS_API_KEY_FILE` | key file from TTS configuration | Provide either a key or its file path. An explicit key takes precedence. |
| `OPENCODE_API_KEY` | native OpenCode Console credential | Credential for the optional research and game adapters. |
| `XUPON_ROOT` | discovered installation directory | Export this in the shell when locating a separate installation before launch. |
| `XUPON_CONFIG_DIR` | `config` in the installation | Directory containing the regional and provider-selection profiles. |

## Configuration files

| Configuration | What belongs there |
| --- | --- |
| [Regional template](../../config/regional.example.json) and [provider template](../../config/providers.example.json) | Persistent alternatives to the regional and provider-selection environment settings. |
| [Cloud template](../../config/cloud.example.json) and [voice template](../../config/tts.example.json) | Project ID, voice ID, synthesis model, stability, base direction and key-file location. |
| [Speakers template](../../config/speakers.example.json) | Optional identification model and allowed Speaker Library IDs. |
| [Research template](../../config/research.example.json) and [games template](../../config/play-tv.example.json) | Opt-in switches, research timeouts and sessions, Windows game paths and skill location. |
| [Audio template](../../config/audio.example.json) | Optional output selection for the legacy Windows player and collector. The streaming host follows the Windows defaults. |
| [Pipeline settings](../../config/pipeline.json) | Follow-up and hesitation windows, memory lifetime and location, playback buffering and metrics output. |
| [English feedback bank](../../config/waiting-audio.en.json) and [Portuguese feedback bank](../../config/waiting-audio.json) | Waiting and listening audio settings, delay and preset definitions. |

## Local files

| Location | Contents |
| --- | --- |
| `models/` | Shared ONNX assets and the selected wake classifier. |
| `data/xupon/` | Collector recordings and their session metadata. |
| `data/people/` | Profile Markdown, enrollment samples, secret verifiers and notification test state. |
| `data/calendar/calendar.sqlite3` | Calendar events, reminder state and holiday cache. |
| `data/conversation.json` | Saved text of the active conversation and its expiration. |
| `data/opencode-research/`, `data/play-tv/` | Optional service state and game jobs. |
| `data/waiting-audio/`, `data/system-audio/` | Generated WAVs and manifests for prerecorded feedback. |
| `logs/` | Worker and native host diagnostics, per-turn timing records and any locally produced benchmark reports. |

Household profiles, recordings, credentials and generated artifacts belong to the installation. Share configuration shapes from the public templates. [Provider setup](../guides/providers.md) · [What is sent to each service](../guides/features.md#where-your-data-goes)

## Configure from a phone or computer

Start Xupon and open the HTTP address shown in the terminal footer on a device on the same trusted network. Every device on the connected private IPv4 subnet can read the conversation and edit settings. HTTP carries new credentials over this network. Use a trusted household network and keep port 8765 inside it.

Open **Voice & services** to enter an ElevenLabs key and voice ID or choose the transcription service. **Google account** accepts a project ID. With the Google Cloud CLI installed on the assistant host, choose **Connect Google account**, open Google's consent page and paste its authorization code into the dashboard. **Preferences** includes display and speech languages, time zone, city and units. **Save and apply** waits for the current interaction to finish. A locked field shows an active launcher or environment override.

Linux clients use the host's LAN IPv4 address. With WSL's default NAT the displayed address can be private to the Windows host. Use mirrored networking on a supported Windows/WSL installation and allow inbound TCP 8765 from the local subnet through the Windows and Hyper-V firewalls. Choose the mirrored LAN interface address if the machine has multiple adapters. [WSL networking](https://learn.microsoft.com/windows/wsl/networking)
