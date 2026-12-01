# Install Xupon with a microphone

Run the following commands from the repository root. The default streaming setup uses a Linux worker in WSL and a native audio host on x86-64 Windows. On a Linux desktop, select the legacy pipeline for PulseAudio and PortAudio.

## Install prerequisites and the worker

Use Python 3.11 or 3.12 and Rust with edition 2024 support. On Ubuntu or WSL with Ubuntu, install the compiler and audio libraries, then run setup. The first setup needs network access for dependencies and shared models. [Rust installation](https://rustup.rs/)

```sh
sudo apt install build-essential curl python3-venv libportaudio2 libspeexdsp1 pulseaudio-utils
bash scripts/setup.sh
```

Setup creates the local Python environment, installs the ONNX runtime and the managed SearXNG dependency, creates missing configuration files and builds the release binary. It also builds the Windows host when WSL can run `powershell.exe`. Run setup again to refresh dependencies on an existing checkout. [Setup script](../../scripts/setup.sh)

For development, run `make setup` after installing the system packages. It prepares the Python and Rust toolchains and registers the commit checks in your clone. [Development commands](../../AGENTS.md#verify-a-change)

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

Configure transcription, Gemini and your speaking voice using the [provider setup guide](providers.md). Start the assistant with `make run` on WSL or `make run ARGS="--pipeline legacy"` on native Linux. Use `make run ARGS=--help` to list options. Say the wake word, wait for the listening indicator, then ask a question. Press **Q** to exit. [What to ask Xupon](features.md) · [Modes and keyboard controls](../reference/controls.md)
