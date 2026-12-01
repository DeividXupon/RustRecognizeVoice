# Install Xupon with a microphone

Run the following commands from the repository root. The default streaming setup uses a Linux worker in WSL and a native audio host on x86-64 Windows. On a Linux desktop, select the legacy pipeline for PulseAudio and PortAudio.

## Run the demo in Docker

Use Make, a running Docker daemon for Linux containers, and Docker Compose 2.24 or later. The first build downloads dependencies and shared audio models. [Install Docker Compose](https://docs.docker.com/compose/install/)

```sh
make docker-build
make docker-up
make docker-attach
```

`make docker-build` compiles Xupon and installs its runtime dependencies in the image. `make docker-up` starts the demo in the background. Compose reads `.env` when present. [Environment template](../../.env.example)

`make docker-attach` opens the running demo. Press **Ctrl+P**, then **Ctrl+Q**, to return to your terminal and leave the demo running. `make docker-shell` opens Bash in the running container. Run `exit` to return to the host. `make docker-down` removes the container and keeps the `data` volume.

Follow the native installation below to use a microphone or the web dashboard.

## Install prerequisites and the worker

Run the local bootstrap with Make, Bash and network access.

```sh
make bootstrap
```

On Debian, Ubuntu and Ubuntu in WSL, bootstrap installs missing compiler, Git, curl and audio packages through APT. Package installation may require `sudo`. On macOS, install the command-line tools with `xcode-select --install` if needed. On other Linux distributions, provide a C compiler, Git, curl, PortAudio, SpeexDSP and the PulseAudio utilities through the system package manager.

Bootstrap reuses Python 3.11 or 3.12 and Rust 1.88 or later when available. It downloads missing toolchains into `.runtime/`, saves an incompatible `.venv` there before replacing it and creates `.env` only when missing. It installs worker dependencies, managed SearXNG and shared models, initializes configuration and builds the terminal binary. On x86-64 Ubuntu in WSL, setup also builds the Windows audio host when `powershell.exe` is available. [Bootstrap script](../../scripts/bootstrap.sh) · [Setup script](../../scripts/setup.sh)

For development, run `make setup` with the local prerequisites in place to install development tools and register the commit checks in your clone. [Development commands](../../AGENTS.md#verify-a-change)

## Choose a wake word

**Supply the Xupon classifier separately** as `models/xupon.onnx`. Setup downloads its shared feature extractors, Silero VAD and Smart Turn. Keep the classifier alongside `melspectrogram.onnx` and `embedding_model.onnx`. The detector report includes the checksum of the evaluated classifier and instructions for verifying its scores. [Wake-word model and training](../wake-word.md)

If GitHub returns an expired link for an openWakeWord release asset, setup requests a fresh download link once. It verifies each downloaded file against its pinned SHA-256 digest before installing it.

If you do not have the Xupon classifier, you can test detection with the public “hey jarvis” classifier. Launch this from WSL and say “hey jarvis”. On native Linux, include `--pipeline legacy` inside `ARGS`. The model determines the phrase. The `--word` option changes its display name. Use 0.5 as a starting threshold for this local test of the public model.

```sh
.venv/bin/python scripts/download-models.py --test-model
make run ARGS='--model models/hey_jarvis_v0.1.onnx --word "hey jarvis" --threshold 0.5 --no-transcription'
```

## Check audio before enabling cloud services

With the Xupon classifier in place, list devices and run detection in the environment you use.

| Environment | List inputs | Start local detection |
| --- | --- | --- |
| WSL with the Windows audio host | `make run ARGS=--list-devices` | `make run ARGS=--no-transcription` |
| Linux with PulseAudio and PortAudio | `make run ARGS="--pipeline legacy --list-devices"` | `make run ARGS="--pipeline legacy --no-transcription"` |

Speak the wake word. The dashboard should show a microphone level, detector score and activation. If the detector is waiting for a model or the input stays silent, use the [audio diagnostics](troubleshooting.md).

## Have a conversation

Configure the intent and reply providers, then run `make run` to chat by keyboard. Type your message and press **Enter** to send it. Use **Ctrl+C** to exit.

For voice, configure transcription and synthesis and run `make run ARGS="--pipeline streaming"` on WSL or `make run ARGS="--pipeline legacy"` on native Linux. Say the wake word, wait for the listening indicator, then ask a question. Press **Q** to exit. Use `make run ARGS=--help` to list launch options. [Provider setup](providers.md) · [What to ask Xupon](features.md) · [Modes and keyboard controls](../reference/controls.md)
