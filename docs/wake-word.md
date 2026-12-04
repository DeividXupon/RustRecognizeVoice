# Wake-word model and training

The evaluated Xupon classifier takes float32 embeddings of shape `[batch, 16, 96]` and returns one score per example. The terminal distribution includes Xupon and Hey Jarvis. Setup downloads the shared openWakeWord extractors, `melspectrogram.onnx` and `embedding_model.onnx`, into `models/`. A file named `models/xupon.onnx` or `models/hey_jarvis_v0.1.onnx` takes precedence over its bundled counterpart. Hey Jarvis is the pretrained openWakeWord model distributed under CC BY-NC-SA 4.0. [openWakeWord model license](https://github.com/dscripka/openWakeWord#license)

In **Setup → Wake word**, upload a self-contained openWakeWord classifier as an `.onnx` file up to 8 MiB. The browser sends the file to the Xupon host, which checks for a compatible embedding input and single probability output before storing it under `data/wake-models/`. Select a model to apply it after the current interaction. Xupon starts at 0.75 with one confirming frame and a two-second cooldown. Hey Jarvis and uploaded classifiers start at 0.5. The classifier determines the recognized phrase. The name entered with the upload and the `--word` flag are display labels.

## Reproduce the detector settings

With openWakeWord 0.6.0, the backend feeds mono PCM16 at 16 kHz in blocks of 1,280 samples. At startup it feeds 50 silent blocks and discards their scores. Live resets after activation, playback or device changes restore a copy of this warmed state. This keeps prior speech out of the next prediction and lets the microphone continue delivering 20 ms blocks. The adapter snapshots the temporal buffers of the pinned ONNX implementation. On an openWakeWord upgrade, verify that successive resets still reproduce the original per-frame scores. [Reset regression](../tests/backend/wake/integration/test_detector_reset.py)

The evaluation used a threshold of **0.999622**, one confirming frame and a **2-second cooldown**. To use those settings in the terminal, pass `--threshold 0.999622 --confirm-frames 1 --cooldown-ms 2000`. A crossing inside the cooldown is discarded. The score must drop below threshold and rise again to trigger another event.

The expected SHA-256 of the evaluated classifier is `59d2a29646b86de48d9443662fe18b2be7edac1c844dcbdff7ae46d6e104ea98`. From the repository root, check a local mono WAV against the reference implementation:

```sh
.venv/bin/python scripts/usar_xupon.py recording.wav --assets models
```

## What the evaluation measured

The supplied November 2026 training report used 50,000 augmented positives, split by voice and original recording into 41,500 training, 4,000 validation and 4,500 test examples. Its 9,697 negatives included similar phrases, synthetic speech, English and Portuguese FLEURS speech, noise and silence. Training used frozen extractors and a T4 GPU. The final evaluation used CPU mel features, with scores checked against the public openWakeWord API. [Report and dataset attribution in Portuguese](detector-xupon.md) · [Metrics and subgroup counts](xupon-openwakeword-metrics.json)

| Held-out test | Result reported |
| --- | --- |
| Positive clips | 4,487 of 4,500 detected (99.71%) |
| Negative clips | 0 activations in 1,988 clips |
| Concatenated negatives | 0 activations over 2.163 hours |
| Mixed stream | 100 of 100 calls detected, 0 additional events over 17.85 minutes |

The positive test represents eight voices and 90 original recordings. Augmentations share sources, pronunciation was not manually reviewed, and negative-speaker independence was not established. A local integration check compared 24 clips against the reference API. Scores matched exactly and both implementations detected 23 of the 24. Live room performance still needs separate measurement with the target microphone. Check false activations per hour, missed calls and detection latency together after changing the classifier, threshold, filtering or confirmation count.

## Change the activation policy

The Python worker owns the threshold crossing and publishes each accepted wake. Both voice modes use that decision. The worker uses the selected classifier's threshold unless the invocation supplies `--threshold`. The terminal displays the reported settings. Update the shared frame sequences when intentionally changing the policy. [Worker policy](../backend/xupon/voice_interaction/wake_word/policy.py) · [CLI defaults](../frontend/src/cli.rs) · [Frame fixtures](../contracts/wake-policy.json)

```sh
.venv/bin/python scripts/test-backend.py test_wake_policy
cargo test --locked detection_reference
```

These tests verify event timing, cooldown and repeat behavior against known frames. To evaluate recognition quality, use independent recordings with deliberate calls at different distances and volumes, then run negative audio such as conversation and TV. Report missed calls, hours of negative audio, false activations per hour and detection latency with the chosen threshold. Keep the speaker and original recording together when splitting data. [Policy regression tests](../tests/backend/wake/domain/test_wake_policy__wakepolicy.py) · [Rust parity tests](../frontend/src/interaction/detection_reference.rs)

## Train the classifier

The optional [augmentation tool](../scripts/augment-wakeword-audio.py) reads original WAVs and a source manifest, generates 40 natural and 10 experimental variants per source, and records hashes, transform parameters and a suggested split by voice. Use an isolated environment for its audio dependencies. With the expected source corpus in `data/xupon-1000-variacoes/`, preview a batch of two sources from the checkout:

```sh
python3 -m venv --without-pip .runtime/audio-augmentation
.venv/bin/python -m pip --python .runtime/audio-augmentation/bin/python install 'librosa==0.11.0'
.runtime/audio-augmentation/bin/python scripts/augment-wakeword-audio.py --workers 4 --limit-sources 2
```

Remove `--limit-sources` to resume the batch. Completed outputs are verified when resuming. Use another `--output` directory if the source manifest, generator or parameters change. Review pronunciation and intelligibility across profiles before selecting training material. The generated variants share their source speaker. [Portuguese augmentation guide](treinamento.md#criar-variações-locais-das-gravações)

To train a new classifier, choose the phrase and pronunciation, listen to the generated positives, and include similar-sounding negatives, conversation, TV and realistic room noise. Keep variants of a given speaker and source recording together in one split. Export a compatible ONNX classifier and select it with `--model`. The upstream training workflow assumes English in parts of its data generation. Validate pronunciation with native speakers and independent recordings when adapting it to another language. [Upstream training notebook](https://github.com/dscripka/openWakeWord/blob/main/notebooks/automatic_model_training.ipynb) · [Training configuration](https://github.com/dscripka/openWakeWord/blob/main/examples/custom_model.yml)
