# Run modes and controls

Run commands from the checkout. The installed command-line interface lists its options with `cargo run --locked -- --help`. The launch script also prepares missing local configuration and selects the installed audio libraries. [Command-line definitions](../../frontend/src/cli.rs)

## Choose a run mode

| Goal | Command |
| --- | --- |
| Try the interface without audio or accounts | `cargo run --locked -- --demo` |
| Preview animated eyes | `cargo run --locked -- --demo --eyes` |
| Talk to Xupon using Windows streaming audio from WSL | `bash scripts/run.sh` |
| Talk to Xupon with Linux audio | `bash scripts/run.sh --pipeline legacy` |
| Detect the wake word locally | `bash scripts/run.sh --no-transcription` |
| Transcribe without generating a reply | `bash scripts/run.sh --no-answer` |
| Read replies with voice synthesis off | `bash scripts/run.sh --no-voice` |
| Use the eyes view while talking | `bash scripts/run.sh --eyes` |
| Collect recordings for training | `bash scripts/run.sh --collect` |

Add `--pipeline legacy` to listening modes on native Linux. On WSL, choosing an explicit PortAudio device with `--device` or PulseAudio with `--playback-backend pulse` also selects the legacy listening path.

| Option | Effect |
| --- | --- |
| `--list-devices`, `--device INDEX` | Inspect the default streaming devices, or add `--pipeline legacy` to list PortAudio inputs and select an index. |
| `--model PATH`, `--word LABEL` | Select the ONNX wake classifier and its display name. Keep shared extractors beside the classifier. |
| `--threshold SCORE`, `--confirm-frames COUNT`, `--cooldown-ms MS` | Set minimum score, consecutive 80 ms frames, and minimum time between activations. Use the measured settings for your classifier. [Detector evaluation](../wake-word.md) |
| `--raw-audio`, `--denoise` | Raw audio is the default. Select optional noise reduction explicitly and collect and evaluate with the same preprocessing. |
| `--playback-backend BACKEND` | Choose `auto`, `windows` or `pulse`. The streaming host uses Windows WASAPI. For legacy or collection, `auto` can use the Windows player on WSL. |
| `--samples-dir PATH` | Set the collector's output directory. The default is `data/xupon` in the installation. |
| `--python PATH`, `--cloud-project PROJECT_ID` | Override the worker's Python interpreter or the Google Cloud project for one invocation. |

Explicit relative `--model` and `--samples-dir` paths are resolved from your shell's current directory. Their built-in defaults are relative to the installation.

## Dashboard and panels

| Context | Controls |
| --- | --- |
| Dashboard | **Q** or **Ctrl+C** exits. **Esc** closes a visible panel first. Use **↑/↓** or **Page Up/Page Down** to scroll the transcript. |
| Demo or live playback | **Space** simulates activation in the demo. During a spoken reply, it stops the current audio and the written reply can continue. |
| Detector | **+** or **=** raises the threshold. **−** (the minus key) lowers it. Lower values increase sensitivity. |
| Eyes | Start with `--eyes`; **Tab** switches between the eyes and dashboard. |
| Calendar | **C** opens or refreshes. **←/→** move by day, **↑/↓** by week and **[** or **]** by month. **T** selects today. **Page Up/Page Down** scroll the agenda. |
| Weather | **W** reopens the most recent forecast snapshot. Ask again to fetch fresh data. |
| Notifications | **N** opens settings for the current requester. **T** schedules a test, **Enter** confirms receipt, **R** refreshes, **I** and **A** select the iPhone or Android store link. Use **↑/↓** or **Page Up/Page Down** to scroll. |

## Sample collection

In `--collect` mode the microphone starts idle. Record one utterance per sample. The default target is 200 samples. You can exit and resume with the same directory. [Training guide](../wake-word.md#record-and-train)

| Input | Main collector | With the list open |
| --- | --- | --- |
| Left click | Start or stop and save a recording | Select a row or operate its controls |
| Middle click / **P** | Play or stop the latest recording | Play or stop the latest recording |
| Right click | Delete the latest recording | Delete the latest recording |
| **Space** | Start or stop recording | Toggle recording |
| **L** | Open the recording list | Close the list |
| **Backspace** | Delete the latest recording | Delete the selected recording, as does **Delete** |
| **↑/↓**, mouse wheel, **Page Up/Page Down**, **Enter** | — | Select an item and play it with **Enter** |
| **Esc** | Exit | Return to the main collector |
