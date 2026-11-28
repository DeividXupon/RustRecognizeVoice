"""Convert device samples to ordered 80 ms mono frames."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.devices.ports import FloatSamples, PCM16Samples

SAMPLE_RATE = 16_000
FRAME_SIZE = 1_280  # 80 ms, tamanho recomendado pelo openWakeWord.

class VoiceCleaner:
    """Preserve input sample count while filtering and denoising fixed-size Speex blocks."""

    HOP = 160  # At 16 kHz each block is 10 ms. SpeexDSP overlap-add introduces one block of delay.

    def __init__(self) -> None:
        """Create the native preprocessor and high-pass filter. Release native state if configuration fails."""
        self.state = None
        import ctypes as ct
        from ctypes.util import find_library

        import numpy as np
        from scipy.signal import butter

        self.ct = ct
        candidates = [
            find_library("speexdsp"), "libspeexdsp.so.1", "libspeexdsp.dylib", "libspeexdsp-1.dll",
            str(Path(".runtime/audio/root/usr/lib/x86_64-linux-gnu/libspeexdsp.so.1").resolve()),
        ]
        self.lib = None
        for candidate in candidates:
            if candidate:
                try:
                    self.lib = ct.CDLL(candidate)
                    break
                except OSError:
                    continue
        if self.lib is None:
            raise RuntimeError(localized("frames.noise_reduction_requires_libspeexdsp1_on_wsl"))
        self.lib.speex_preprocess_state_init.argtypes = [ct.c_int, ct.c_int]
        self.lib.speex_preprocess_state_init.restype = ct.c_void_p
        self.lib.speex_preprocess_run.argtypes = [ct.c_void_p, ct.POINTER(ct.c_int16)]
        self.lib.speex_preprocess_run.restype = ct.c_int
        self.lib.speex_preprocess_ctl.argtypes = [ct.c_void_p, ct.c_int, ct.c_void_p]
        self.lib.speex_preprocess_ctl.restype = ct.c_int
        self.lib.speex_preprocess_state_destroy.argtypes = [ct.c_void_p]
        self.lib.speex_preprocess_state_destroy.restype = None
        self.state = self.lib.speex_preprocess_state_init(self.HOP, SAMPLE_RATE)
        if not self.state:
            raise RuntimeError(localized("frames.could_not_initialize_noise_reduction"))
        try:
            # The control numbers come from speex_preprocess.h (DENOISE, AGC and NOISE_SUPPRESS in
            # dB). Preserve every block regardless of the VAD result.
            for request, value in ((0, 1), (2, 0), (18, -20)):
                argument = ct.c_int(value)
                if self.lib.speex_preprocess_ctl(self.state, request, ct.byref(argument)) != 0:
                    raise RuntimeError(localized("frames.could_not_configure_noise_reduction"))
        except Exception:
            self.close()
            raise
        self.sos = butter(2, 70, btype="highpass", fs=SAMPLE_RATE, output="sos")
        self.zi = np.zeros((self.sos.shape[0], 2))
        self.pending = np.empty(0, dtype=np.int16)
        self.skip = self.HOP
        self.received = 0
        self.returned = 0

    def _run(self, pcm: PCM16Samples) -> PCM16Samples:
        """Buffer incomplete blocks, filter complete hops and remove the first hop of processing delay."""
        import numpy as np
        from scipy.signal import sosfilt

        assert self.lib is not None
        self.pending = np.concatenate((self.pending, pcm))
        result = []
        while self.pending.size >= self.HOP:
            block = self.pending[:self.HOP].astype(np.float64)
            self.pending = self.pending[self.HOP:]
            block, self.zi = sosfilt(self.sos, block, zi=self.zi)
            output = np.rint(np.clip(block, -32768, 32767)).astype(np.int16)
            self.lib.speex_preprocess_run(self.state, output.ctypes.data_as(self.ct.POINTER(self.ct.c_int16)))
            if self.skip:
                output = output[self.skip:]
                self.skip = 0
            result.append(output)
        return np.concatenate(result) if result else np.empty(0, dtype=np.int16)

    def push(self, pcm: PCM16Samples) -> PCM16Samples:
        """Process a chunk and account for its samples so finish can preserve the original duration."""
        if self.state is None:
            raise RuntimeError(localized("frames.audio_processing_has_already_ended"))
        self.received += len(pcm)
        output = self._run(pcm)
        self.returned += len(output)
        return output

    def finish(self) -> PCM16Samples:
        """Pad the final hop, return only samples attributable to the input, then free native state."""
        import numpy as np

        if self.state is None:
            return np.empty(0, dtype=np.int16)
        try:
            # Pad the last input block and flush the DSP delay to preserve the original recording
            # duration.
            padding = (-len(self.pending)) % self.HOP + self.HOP
            return self._run(np.zeros(padding, dtype=np.int16))[:self.received - self.returned]
        finally:
            self.close()

    def close(self) -> None:
        """Destroy the native Speex state once."""
        if self.state is not None:
            assert self.lib is not None
            self.lib.speex_preprocess_state_destroy(self.state)
            self.state = None

    def __del__(self) -> None:
        """Release any remaining native state during finalization."""
        self.close()


class AudioFrames:
    """Convert input at its native sample rate into mono 16 kHz frames for the classifier."""

    def __init__(self, sample_rate: int, clean_audio: bool = False) -> None:
        """Set up resampling and optional cleaning for one input generation."""
        import numpy as np
        import soxr

        self.pending = np.empty(0, dtype=np.float32)
        self.clean_pending = np.empty(0, dtype=np.int16)
        self.cleaner = VoiceCleaner() if clean_audio else None
        self.resampler = (
            soxr.ResampleStream(sample_rate, SAMPLE_RATE, 1, dtype="float32", quality="HQ")
            if sample_rate != SAMPLE_RATE else None
        )

    def push(self, samples: FloatSamples) -> Iterator[PCM16Samples]:
        """Mix channels, resample and yield complete fixed-size frames while retaining the tail."""
        import numpy as np

        mono = samples.mean(axis=1, dtype=np.float32) if samples.ndim == 2 else samples
        mono = np.asarray(mono, dtype=np.float32)
        if not np.isfinite(mono).all():
            raise ValueError(localized("frames.the_microphone_returned_invalid_samples"))
        if self.resampler is not None:
            mono = self.resampler.resample_chunk(mono)
        self.pending = np.concatenate((self.pending, mono))
        while self.pending.size >= FRAME_SIZE:
            chunk = self.pending[:FRAME_SIZE]
            self.pending = self.pending[FRAME_SIZE:]
            pcm = np.rint(np.clip(chunk, -1.0, 1.0) * 32767).astype(np.int16)
            if self.cleaner is None:
                yield pcm
            else:
                self.clean_pending = np.concatenate((self.clean_pending, self.cleaner.push(pcm)))
                while self.clean_pending.size >= FRAME_SIZE:
                    yield self.clean_pending[:FRAME_SIZE].copy()
                    self.clean_pending = self.clean_pending[FRAME_SIZE:]

    def finish(self) -> PCM16Samples:
        """Flush the resampler and cleaner and return remaining samples for recording."""
        import numpy as np

        if self.resampler is not None:
            tail = self.resampler.resample_chunk(np.empty(0, dtype=np.float32), last=True)
            self.pending = np.concatenate((self.pending, tail))
        result: PCM16Samples = np.rint(np.clip(self.pending, -1.0, 1.0) * 32767).astype(np.int16)
        self.pending = np.empty(0, dtype=np.float32)
        if self.cleaner is not None:
            result = np.concatenate((self.clean_pending, self.cleaner.push(result), self.cleaner.finish()))
            self.clean_pending = np.empty(0, dtype=np.int16)
        return result

    def close(self) -> None:
        """Release the optional native cleaner when the device changes."""
        if self.cleaner is not None:
            self.cleaner.close()
