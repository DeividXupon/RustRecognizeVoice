# Change a voice turn

Follow the recording through capture, recognition, response and playback. Use the turn ID to establish which owner can still publish a result.

## From wake to a final transcript

The portable capture adapter reads the current default PortAudio input when opening or reopening a stream. It pins the selected index for the device name, format and capture stream. An explicit device index overrides the system default. WSLg can use its default PulseAudio source. [Device discovery](../../backend/xupon/adapters/audio/portaudio/devices.py) · [Capture and reconnection](../../backend/xupon/adapters/audio/portaudio/microphone.py)

The capture layer resamples device input to mono 16 kHz. Flushing the resampler returns its buffered tail so the result preserves the duration of the input. The worker feeds ordered frames to the classifier. A confirmed threshold crossing starts a backend turn. The wake decision has its own threshold, confirmation count and cooldown. Adjusting those settings changes false activations and missed calls. [Activation policy](../../backend/xupon/voice_interaction/wake_word/policy.py) · [Detector evaluation](../wake-word.md)

After activation, the streaming pipeline waits for speech onset. It can send up to 320 ms of buffered audio so the recognizer receives the first phonemes. During a pause, Silero VAD and Smart Turn help decide when to finish. Smart Turn runs off the capture loop. Speech resuming invalidates an older completion decision. Streaming recognizers can publish partials to the display. Parakeet buffers the utterance through the local endpoint and provides the final transcript. Legacy uses a local silence timeout and also tracks transcript progress when the provider supplies it. Test both paths when changing their shared recognition interface. [Capture](../../backend/xupon/voice_interaction/capture/) · [Recognition providers](providers.md#uncloseai-parakeet-v3) · [Endpoint tests](../../tests/backend/voice/application/test_transcription__endpoints.py)

The audio models serve different purposes. Silero detects speech in short PCM windows. Smart Turn estimates whether an utterance sounds complete, which lets a thinking pause extend capture. The provider's final transcript arrives after the local commit. Test pauses, STT stalls and resumed speech separately so a slow network cannot masquerade as the end of a command. [Silero VAD](https://github.com/snakers4/silero-vad/tree/v6.2.3) · [Smart Turn](https://github.com/pipecat-ai/smart-turn) · [Speech pipeline reference](https://docs.pipecat.ai/pipecat/learn/pipeline)

The terminal can submit a typed message directly to the turn owner. The message uses the configured router and writer, and can refer to other typed turns in the active conversation. A new typed turn retires the active capture or reply and carries no voice identity. It preserves the literal text and leaves the wake-free microphone window closed after the reply. Voice registration and verification stay in the private voice flow. [Terminal controls](../reference/controls.md#dashboard-and-panels)

## Response, interruption and memory

- The turn owner checks the active private interview before routing an ordinary final request. The streaming renderer can hand speech to TTS before the writer finishes. Bounded queues let a slow synthesizer or output device apply backpressure. [Turn owner](../../backend/xupon/voice_interaction/turns/pipeline.py) · [Response streaming](../../backend/xupon/voice_interaction/turns/response.py) · [Synthesis](../../backend/xupon/voice_interaction/speech_output/synthesis.py)
- Space stops current speech while text can continue. A superseding turn cancels outstanding work. Ignore late events for earlier turn IDs or device generations. Open the follow-up listening window after playback finishes. A device change cancels incomplete audio work. [Interruption tests](../../tests/backend/voice/application/test_pipeline__interruption.py) · [Backpressure tests](../../tests/backend/adapters/tts/elevenlabs/test_streaming_backpressure.py)
- The first final question starts the persisted conversation with a 15-minute default lifetime. Each new question extends its deadline to the later of the current expiry or the extension from now. The default extension is 15 minutes, so a question at minute 5 moves expiry to minute 20. An interrupted answer carries a note so the writer can account for speech the user may have missed. Expiry and explicit reset also invalidate short-lived routing references. [Settings](../../config/pipeline.json) · [Memory persistence](../../backend/xupon/conversation/memory.py) · [Memory tests](../../tests/backend/memory/application/test_conversation_memory__memory.py)
- The terminal's **New session** control cancels capture and playback for the current turn, clears the conversation and routing references, and closes the follow-up listening window. The next accepted spoken or typed question starts the new session. The microphone stays available for the wake word. [Terminal controls](../reference/controls.md#dashboard-and-panels)

```sh
.venv/bin/python scripts/test-backend.py test_pipeline test_smart_turn test_streaming_backpressure test_conversation_memory test_routed_turns
```

The tests use synthetic audio, clocks and providers for cancellation, stale responses, device loss and fallback behavior. ONNX integration tests exercise the shared models downloaded during setup. Measure false activations, acoustic echo and room-specific recognition with independent recordings or the target microphone.

## Stream a spoken reply

The ElevenLabs adapter reads incoming audio independently of device playback. It can fall back from the dialogue WebSocket to sentence-level HTTP if the first transport fails before any audio arrives. Once audio has arrived, restarting synthesis could make the user hear part of the answer twice. Completion requires the provider's end marker and the player draining its output. A short device queue bounds cancellation delay. [Streaming adapter](../../backend/xupon/adapters/tts/elevenlabs/streaming.py) · [WebSocket buffers and timeouts](https://websockets.readthedocs.io/en/15.0.1/topics/keepalive.html)

Local waiting sounds, attention cues and research confirmations share the same output as the reply. The active audio cue profile supplies clips by purpose. Filler waits for the router's intent and yields to a fast or clarifying reply. Check ordering with both slow and fast searches and cancel while the player is busy. [Audio cue profiles](frontend-worker.md#local-web-dashboard) · [Playback scenarios](../../tests/backend/voice/application/test_waiting_audio__presets.py)

The assistant selects a cue when its playback condition is met. Selecting an uncached spoken cue starts background synthesis and lets the current interaction continue. Once the WAV is ready, playback reuses it on subsequent selections. Preview playback and the worker share the same cache and serialize missing recordings so a cue is synthesized once per voice and text.

### Bundled audio cues

**Xupon default** provides thirty spoken cues per language and one shared wordless research tone. Brazilian Portuguese is used for Portuguese speech settings and English is the fallback. The waiting category gives the reply two seconds to become ready before it can speak. Research cues distinguish the start of a web search from the point when usable sources arrive. The research tone starts with a short pair of notes followed by silence within a four-second loop. The final reply ends the loop. [Portuguese catalog](../../backend/xupon/assets/audio-cues/pt-BR.json) · [English catalog](../../backend/xupon/assets/audio-cues/en.json)

The spoken scripts are brief, varied, and tied to the actual state of the turn. A listening acknowledgement confirms attention without committing to an action. A service error gives a simple way to retry, and a farewell for an unfinished conversation avoids implying that work will continue. The research tone provides occasional progress feedback without repeating speech. [OpenAI Realtime prompting guide](https://developers.openai.com/api/docs/guides/voice-prompting?voice-api=realtime) · [Google acknowledgement guidelines](https://developers.google.com/assistant/conversation-design/acknowledgements) · [Google earcon guidelines](https://developers.google.com/assistant/conversation-design/earcons)

### Legacy playback

The legacy player uses the installed Windows helper on WSL and system output elsewhere. An explicit PulseAudio selection uses the Linux sound server. PulseAudio playback completes when the output drains. Stopping playback interrupts the writer, and output failures are reported to the caller.

The Windows helper opens the configured endpoint and confirms that audio has started. An invalid endpoint, startup error or missing confirmation fails playback. The helper accepts cancellation through a separate signal so closing standard input allows playback to continue. Stopping playback waits for the helper to exit. [Playback implementation](../../backend/xupon/voice_interaction/speech_output/playback.py)

## Measure audio delivery

For Linux startup, continuous listening, committed calendar turns and interruption on a Raspberry Pi, run the corresponding offline workload. It measures the packaged application and records its memory and timing alongside the product outcome. [Linux benchmark guide](benchmarks.md)

Choose the measurement that matches the change.

| Question | Method | Interval |
| --- | --- | --- |
| When did the user start hearing the response? | Open a turn in Activity or query `turn_metrics` in the [installation database](storage.md). To measure sound at the listener, record the real speaker output. | `response_latency_ms` spans last detected speech to confirmed reply output when both timestamps exist. |
| How long do the text and voice transports take together? | Run [benchmark-pipeline.py](../../scripts/benchmark-pipeline.py). | Writer request to first audio delivered to the client. Legacy delivers a complete WAV. Streaming delivers the first PCM block. |
| How long do request understanding and execution take? | Use the request evaluation for text-stage latency and `voice.turn` for packaged audio timing. | Final text input to the evaluated reply, and end of speech to playback. |

Preview the transport benchmark offline.

```sh
.venv/bin/python scripts/benchmark-pipeline.py --count 30
```

Adding `--live` uses the configured Gemini and ElevenLabs accounts. Thirty pairs make 60 text generations and 60 synthesis turns. Sentence fallback can make additional TTS requests. The script alternates which transport runs first and saves timings, fixed questions, answers and errors in a local JSON report. Optional `--save-audio 1` retains the first pair of WAVs. Normal pipeline telemetry stores timing and status without the conversation content.

### Historical transport measurement

An earlier 30-pair run using the same model, voice and settings in both modes reported the following client delivery times. Its report was stored locally as `logs/benchmark-pipeline-30-pairs-v2.json`.

| Time to first audio at the client | Legacy | Streaming |
| --- | ---: | ---: |
| Median | 2,988 ms | 2,025 ms |
| p95 | 5,007 ms | 2,699 ms |

The difference between the medians was 32.21%. The median reduction calculated pair by pair was 34.93%. Of the streaming turns, 21 used WebSocket and nine used HTTP fallback. Mean audio duration was 4.77 seconds in legacy and 4.75 seconds in streaming. Each transport generated its own answer. This measurement excludes routing, STT, endpoint detection, playback hardware, presets and history.
