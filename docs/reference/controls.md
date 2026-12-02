# Run modes and controls

Run commands from the checkout. The installed command-line interface lists its options with `cargo run --locked -- --help`. The launch script also prepares missing local configuration and selects the installed audio libraries. [Command-line definitions](../../frontend/src/cli.rs)

## Choose a run mode

| Goal | Command |
| --- | --- |
| Try the dashboard without audio or accounts | `make dev ARGS=--demo` |
| Preview animated eyes | `make run ARGS=--demo` |
| Talk from the eyes view with the default system microphone | `make run` |
| Detect the wake word locally | `make dev ARGS=--no-transcription` |
| Transcribe without generating a reply | `make dev ARGS=--no-answer` |
| Read replies with voice synthesis off | `make dev ARGS=--no-voice` |
| Chat without audio devices | `make dev` |

Automatic audio uses the installed WASAPI host on Windows or WSL and the portable pipeline elsewhere. An explicit PortAudio device or PulseAudio output also selects the portable pipeline.

| Option | Effect |
| --- | --- |
| `--list-devices`, `--device INDEX` | Inspect the WASAPI endpoints or list PortAudio inputs with the system default marked `*`. Use an index to override the input. |
| `--pipeline MODE` | Use `auto` for system selection, `legacy` for portable audio, or `streaming` to require the WASAPI host. |
| `--model PATH`, `--word LABEL` | Select the ONNX wake classifier and its display name. Keep shared extractors beside the classifier. |
| `--threshold SCORE`, `--confirm-frames COUNT`, `--cooldown-ms MS` | Set minimum score, consecutive 80 ms frames, and minimum time between activations. Use the measured settings for your classifier. [Detector evaluation](../wake-word.md) |
| `--raw-audio`, `--denoise` | Raw audio is the default. Select optional noise reduction explicitly and evaluate the detector with the same preprocessing. |
| `--playback-backend BACKEND` | Choose `auto`, `windows` or `pulse`. In the portable pipeline, automatic output uses the installed Windows player on WSL or the system output. |
| `--python PATH`, `--cloud-project PROJECT_ID` | Override the worker's Python interpreter or the Google Cloud project for one invocation. |

A relative path supplied with `--model` is resolved from your shell's current directory. The default model path is relative to the installation.

## Dashboard and panels

With `make dev`, Xupon opens with the message field focused and uses the configured intent and reply providers without opening audio devices. Type or paste a message and press **Enter** to send. **Esc** returns to the dashboard shortcuts and keeps the draft. Press **/** to focus the field again. In voice sessions the same field is available when replies are enabled. Typed messages share the tools and conversation history of spoken requests. Voice registration and verification use a session with a microphone.

| Context | Controls |
| --- | --- |
| Dashboard | **Q** or **Ctrl+C** exits. **Esc** closes a visible panel first. Use **↑/↓** or **Page Up/Page Down** to scroll the transcript. |
| Error details | **Enter** or **Esc** closes the dialog in the dashboard or eyes view. Use **↑/↓** or **Page Up/Page Down** to read long messages. |
| Demo or live playback | **Space** simulates activation in the demo. During a spoken reply, it stops the current audio and the written reply can continue. |
| Detector | **+** or **=** raises the threshold. **−** (the minus key) lowers it. Lower values increase sensitivity. |
| Eyes during a voice session | **Tab** switches between the eyes and dashboard. |
| Calendar | **C** opens or refreshes. **←/→** move by day, **↑/↓** by week and **[** or **]** by month. **T** selects today. **Page Up/Page Down** scroll the agenda. |
| Weather | **W** reopens the most recent forecast snapshot. Ask again to fetch fresh data. |
| Notifications | **N** opens settings for the current requester. **T** schedules a test, **Enter** confirms receipt, **R** refreshes, **I** and **A** select the iPhone or Android store link. Use **↑/↓** or **Page Up/Page Down** to scroll. |
