# Configure speech and language providers

After [installing the worker](installation.md), choose the capabilities you need. The default spoken conversation uses ElevenLabs for transcription and synthesis and Google Vertex AI for intent routing and writing. Each provider charges its own account for live usage. Local wake detection and the terminal demo can run without credentials.

Use `XUPON_SPEAKER_IDENTIFICATION_PROVIDER=none` to turn off identification independently of transcription, replies and speech output.

## Connect ElevenLabs

1. In your ElevenLabs workspace, choose a voice you can access and copy its voice ID. Put the ID in `voice_id` in your local `config/tts.json`. The launcher also accepts `XUPON_TTS_VOICE_ID`. If you set that only in the launcher's `.env`, export it in the shell before running a Python setup utility directly. [Voice configuration template](../../config/tts.example.json)
2. Create a key in the same workspace. Enable **Speech to Text** for transcription and speaker identification, **Text to Speech** for spoken replies and **Voices: Read** to run the voice-access check. Restrict the key to the capabilities you use. [ElevenLabs authentication](https://elevenlabs.io/docs/api-reference/authentication)
3. From the repository root, enter the key at the hidden prompt. The utility checks access to that voice, then saves the key with mode `0600` at `api_key_file`. To check an existing key without generating audio, use the second command.

```sh
.venv/bin/python scripts/setup-elevenlabs.py
.venv/bin/python scripts/setup-elevenlabs.py --check
```

For a transcription-only installation, provide `ELEVENLABS_API_KEY` in the launcher environment or set `ELEVENLABS_API_KEY_FILE` to your private key file. The recognition adapter can use either without a voice ID. Run `bash scripts/run.sh --no-answer` and check the final transcript. On a Linux desktop include `--pipeline legacy` in launch commands. [Key lookup](../../backend/xupon/adapters/auth/elevenlabs/credentials.py)

Speaker identification is an optional additional ElevenLabs request per utterance. To enable it, register the voices in your ElevenLabs Speaker Library, enable `config/speakers.json`, and list the exact speaker IDs. Associate those IDs with the corresponding local profiles for recognition. [Speaker settings](../../config/speakers.example.json) · [People and reminders](features.md#people-calendar-and-reminders)

## Connect Gemini on Google Cloud

1. Choose a Google Cloud project with billing and Vertex AI enabled (`aiplatform.googleapis.com`). Grant the account inference access to both the routing and writing models. [Vertex AI authentication](https://cloud.google.com/vertex-ai/generative-ai/docs/start/gcp-auth)
2. Set `GOOGLE_CLOUD_PROJECT` in the launcher's environment or set `project_id` in `config/cloud.json`. You can select another project for a single run with `--cloud-project PROJECT_ID`. [Cloud configuration template](../../config/cloud.example.json)
3. For local development, install the Google Cloud CLI and run the command below with the account that has access. Xupon's Gemini client prefers Application Default Credentials (ADC) and can use an existing `gcloud auth login` session when ADC is unavailable. [Set up ADC](https://cloud.google.com/docs/authentication/provide-credentials-adc)

```sh
gcloud auth application-default login
```

Run `bash scripts/run.sh --no-voice` and ask a question to test routing and writing before enabling synthesis. A standalone question normally needs a classification and a written answer. A tool request also needs branch-specific function selection, and an ambiguous follow-up may need a second classification. The calendar speaks its stored outcome directly. [Routing architecture](../architecture.md#intent-routing)

To select **Google Speech** for transcription, enable the Cloud Speech-to-Text API (`speech.googleapis.com`) and set `XUPON_STT_PROVIDER=google`. The legacy Google Speech adapter uses the CLI login from `gcloud auth login`. Google transcription and ElevenLabs synthesis can be selected independently. [Provider settings](../reference/configuration.md)

## Optional web research and games

Install the OpenCode CLI in the worker's environment for either capability. Run `opencode providers login --provider opencode` to create the native Console login in `$XDG_DATA_HOME/opencode/auth.json` (normally under `~/.local/share`), or supply `OPENCODE_API_KEY`. Research accepts an alternative credential file in `credentials_file`. Restart the dashboard after changing credentials. [OpenCode settings loader](../../backend/xupon/adapters/research/opencode/client.py)

- **Research.** Set `enabled` in `config/research.json`. The local service searches public sources using a conversation-specific research session. The default settings can fall back to the configured model when a free model cannot complete the search. The dashboard reports which model produced the evidence. [Research template](../../config/research.example.json)
- **Games.** Set the path of your play-tv skill, Sunshine executable and installed games in `config/play-tv.json`, then enable it. The Windows host must have access to the game executables and any required assets. Use Moonlight on the TV for the streaming destination. To inspect configured game paths and processes from WSL without launching games, run `PYTHONPATH=backend .venv/bin/python -m xupon.features.media_control.service check`. [Media configuration template](../../config/play-tv.example.json)
