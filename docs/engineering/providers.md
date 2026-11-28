# Replace a speech or language provider

Choose the contract for the capability you want to change. The feature owns the interface. The provider directory owns credentials, wire formats and vendor errors. The [startup factories](../../backend/xupon/bootstrap/providers.py) connect the two.

| Capability | Contract | Current implementation |
| --- | --- | --- |
| Speech to text | [SpeechRecognizer and RecognitionStream](../../backend/xupon/voice_interaction/speech_input/ports.py) | [ElevenLabs or Google](../../backend/xupon/adapters/stt/) |
| Intent classification and function selection | [IntentRouter](../../backend/xupon/conversation/routing/contracts.py) | [Gemini router](../../backend/xupon/adapters/intent_routing/gemini/) |
| Reply text | [TextWriter](../../backend/xupon/conversation/routing/replies.py) | [Gemini writer](../../backend/xupon/adapters/llm/gemini/text.py) |
| Text to speech | [SpeechSynthesizer and BatchSpeechSynthesizer](../../backend/xupon/voice_interaction/speech_output/ports.py) | [ElevenLabs speech output](../../backend/xupon/adapters/tts/elevenlabs/) |

## Replace ElevenLabs speech output

1. Add an implementation under `backend/xupon/adapters/tts/<provider>/`. The streaming adapter takes an async sequence of text, yields mono PCM16 at 24 kHz and closes its client on shutdown. The batch adapter accepts text and a cancellation event, and returns a WAV for legacy playback. Honor cancellation before publishing further audio. The output and playback code handles device selection.
2. Register the streaming and batch factories under the new provider name in `Providers.from_config()`. Construct clients only for enabled capabilities. Credentials shared by multiple adapters belong in `adapters/auth/<provider>/`. Keep vendor voice IDs and parsing inside the adapter. [Factory registry](../../backend/xupon/bootstrap/providers.py) · [Audio output](../../backend/xupon/voice_interaction/speech_output/synthesis.py)
3. Document the settings in the public provider guide and supply placeholders for any required configuration. Set `XUPON_TTS_PROVIDER` to the registered name to exercise it. STT and speaker identification have separate configuration. [Installation settings](../reference/configuration.md) · [Set up providers](../guides/providers.md)
4. Use a synthetic voice and a recorded reply in the contract tests. Assert that replacing TTS alone preserves the recognizer and writer. For streaming, verify that an interrupted turn stops producing audio and that a blocked consumer cannot grow the queue indefinitely. Exercise the legacy batch path too. [Provider contracts](../../tests/backend/test_provider_contracts.py) · [Streaming backpressure](../../tests/backend/test_streaming_backpressure.py) · [Batch voice tests](../../tests/backend/test_tts.py)

```sh
.venv/bin/python scripts/test-backend.py test_provider_contracts test_provider_dependencies test_streaming_backpressure test_tts
```

## Change the recognizer, writer or router

A recognizer opens a session, accepts ordered PCM and emits partial, endpoint, final or error events through the recognition callback. The capture code owns wake and end-of-turn policy. [Transcription](../../backend/xupon/voice_interaction/speech_input/transcription.py) · [Recognition tests](../../tests/backend/test_transcription.py)

Compose a replacement writer with the shared route coordinator. It streams reply text and closes its transport. Registration has a separate structured-reply interface. For a new router, map the provider’s structured decisions and native calls to the routing contracts, then register a factory at bootstrap. The router and writer are configured independently. [Writer composition](../../backend/xupon/bootstrap/routed_replies.py) · [Router factories](../../backend/xupon/bootstrap/router.py) · [Routed reply tests](../../tests/backend/test_routed_replies.py)
