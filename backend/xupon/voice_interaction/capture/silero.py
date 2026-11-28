"""Run local, stateful speech activity inference on mono 16 kHz audio."""

from pathlib import Path

from xupon.bootstrap.regional import message as localized

SAMPLE_RATE = 16_000


class SileroVad:
    """Run the local recurrent Silero model on consecutive 32 ms speech frames."""

    def __init__(self, path: str | Path = "models/silero_vad.onnx") -> None:
        """Open the CPU inference session and initialize the recurrent state for a fresh stream."""
        import numpy as np
        import onnxruntime as ort

        if not Path(path).is_file():
            raise RuntimeError(localized("transcription.silero_vad_is_missing_run_venv"))
        options = ort.SessionOptions()
        options.inter_op_num_threads = options.intra_op_num_threads = 1
        self.session = ort.InferenceSession(str(path), sess_options=options,
                                            providers=["CPUExecutionProvider"])
        self.np = np
        self.reset()

    def reset(self) -> None:
        """Zero both recurrent state and waveform context before a new utterance."""
        self.state = self.np.zeros((2, 1, 128), dtype=self.np.float32)
        self.context = self.np.zeros((1, 64), dtype=self.np.float32)

    def probability(self, pcm: bytes) -> float:
        """Score one 512-sample frame and retain its trailing context for the next frame."""
        np = self.np
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32).reshape(1, 512) / 32768.0
        audio = np.concatenate((self.context, samples), axis=1)
        probability, self.state = self.session.run(None, {
            "input": audio, "state": self.state, "sr": np.array(SAMPLE_RATE, dtype=np.int64),
        })
        self.context = samples[:, -64:].copy()
        return float(probability[0][0])
