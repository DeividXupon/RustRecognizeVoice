# Diagnose a voice setup

Start at the first stage that fails. The local demo checks the terminal. Offline detection adds microphone capture and the wake model. Transcription, text replies and spoken replies can then be enabled separately. [Installation and offline checks](installation.md)

| Symptom | What to check |
| --- | --- |
| Xupon opens a virtual input or reports no default microphone | Run `make dev ARGS=--list-devices`. Set the intended microphone as the default in system sound settings, check microphone permission for the terminal, and reopen Xupon. Use `--device INDEX` for an explicit PortAudio input. |
| The demo works, but live mode waits for a model | Check the selection under **Setup → Wake word** and confirm setup installed both shared extractors in `models/`. If using an explicit `--model` path, keep its extractors beside that file. A changing microphone level means input is reaching the worker. |
| Streaming cannot open a device in WSL | Check the default Windows input and output devices and microphone permissions. Run `bash scripts/setup-audio-host.sh`, then `bash scripts/run.sh --list-devices`. Open Activity in the web dashboard and filter for diagnostics or audio devices. |
| Linux or WSLg legacy input is quiet | Run `pactl info` and `pactl list short sources`. Select a physical microphone rather than an output monitor. Use `bash scripts/run.sh --pipeline legacy --list-devices` before supplying a PortAudio device index with `--device INDEX`. |
| A wake fires but there is no final transcript | Run with `--no-answer` and speak after the listening indicator. Check the transcription account and network. With the default STT, the ElevenLabs key needs Speech to Text access. The green indicator also appears in demo mode, which uses simulated input. |
| A transcript appears but the reply fails | Check the project, billing, Vertex AI API and Google authorization for intent routing. Check the selected reply provider under **Services**. For Kilo Gateway, verify the model ID and check the free-model quota or API key. Try `--no-voice` to isolate this stage from TTS. |
| Text appears but speech fails | Confirm the selected ElevenLabs voice belongs to the key's workspace. Run `.venv/bin/python scripts/setup-elevenlabs.py --check` with the correct voice ID. Check the output device and the voice permissions. Use `--playback-backend pulse` to select PulseAudio explicitly. |
| A web research request reports an unavailable capability | Check **Services → Tools → Web research** and inspect the attempted engines in Activity. For SearXNG, confirm that the configured instance is reachable and accepts JSON. [Web research setup](providers.md#optional-web-research) |
| A spoken follow-up receives no response | The streaming microphone window opens after playback and times out. Say the wake word again. After a device disconnect, wait for input to recover and repeat the request. |

## WSL audio paths

The streaming host follows the Windows default console devices and handles their reconnection. If the microphone cannot use a clean loopback reference during playback, press **Space** to stop the current speech before calling Xupon again. Device changes invalidate queued audio from the previous devices.

The legacy pipeline can use WSLg's audio server. Inspect `PULSE_SERVER` and the WSLg Pulse socket, normally `/mnt/wslg/PulseServer`. On Ubuntu you can install `libasound2-plugins` and `pulseaudio-utils`. On Ubuntu 24.04/WSLg x86-64, the following prepares the project-local audio dependencies and launches with them. [Audio bootstrap script](../../scripts/setup-audio-wsl.sh)

```sh
bash scripts/setup-audio-wsl.sh
bash scripts/run.sh --pipeline legacy
```

For Windows playback in the legacy pipeline, run `python3 scripts/setup-windows-audio.py` to prepare the NAudio libraries. Select the output with `--playback-backend windows` or use `--playback-backend pulse` for the Linux sound server.

## Wake-word sensitivity

A score near one is a model output. Speaker, distance, TV audio and room noise can change it. Before adjusting the threshold, try the offline detector with the intended phrase, watch the level and score, and verify the classifier matches the phrase. Compare missed calls and false activations under the same conditions after each change. [Detector settings and evaluation](../wake-word.md)
