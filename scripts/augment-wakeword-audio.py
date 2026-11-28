#!/usr/bin/env python3
"""Local, resumable augmentation. No provider requests or credentials are used.

Run with an isolated environment containing librosa==0.11.0 (see docs/treinamento.md).
"""

from __future__ import annotations

import os
from collections.abc import Generator, Sequence
from typing import TypedDict, Unpack

from numpy.typing import NDArray

for variable in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMBA_NUM_THREADS'):
    os.environ[variable] = '1'

import argparse
import hashlib
import io
import json
import multiprocessing
import sys
import wave
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

import librosa
import numpy as np
import soxr
from scipy.signal import butter, fftconvolve, sosfilt

RATE = 16000
ROOT = Path(__file__).resolve().parents[1]


class Effects(TypedDict, total=False):
    """Optional acoustic parameters of a training transformation."""

    gain: float
    speed: float
    pitch: float
    lowpass: float
    bandpass: tuple[float, float]
    noise: str
    snr: float
    reverb: float
    ring: float
    ring_mix: float
    bits: int
    drive: float
    telephone: bool
    chorus: bool


class Variant(Effects, total=False):
    """Named output profile with its dataset family assigned before jobs are scheduled."""

    name: str
    family: str


def profile(name: str, **options: Unpack[Effects]) -> Variant:
    """Describe one deterministic transformation; the profile name becomes part of the stable output path."""
    return {"name": name, "family": "", **options}


PROFILES = [
    profile('01_volume_suave', gain=.85),
    profile('02_volume_baixo', gain=.35),
    profile('03_volume_forte', gain=1.35),
    profile('04_rapido', speed=1.15),
    profile('05_muito_rapido', speed=1.30),
    profile('06_lento', speed=.85),
    profile('07_muito_lento', speed=.72),
    profile('08_agudo_leve', pitch=1.5),
    profile('09_grave_leve', pitch=-1.5),
    profile('10_agudo', pitch=3),
    profile('11_grave', pitch=-3),
    profile('12_rapido_agudo', speed=1.15, pitch=1.5),
    profile('13_lento_grave', speed=.85, pitch=-1.5),
    profile('14_rapido_grave', speed=1.15, pitch=-1.5),
    profile('15_lento_agudo', speed=.85, pitch=1.5),
    profile('16_microfone_abafado', lowpass=2800),
    profile('17_microfone_fino', bandpass=(350, 6800)),
    profile('18_microfone_lateral', lowpass=3500, gain=.7),
    profile('19_distancia_media', reverb=.2, lowpass=5200, gain=.55),
    profile('20_distancia_longa', reverb=.4, lowpass=3600, gain=.28),
    profile('21_quarto', reverb=.18),
    profile('22_sala', reverb=.35),
    profile('23_corredor', reverb=.65, gain=.6),
    profile('24_atras_da_porta', reverb=.35, lowpass=1800, gain=.4),
    profile('25_rapido_na_sala', speed=1.15, reverb=.35),
    profile('26_lento_distante', speed=.85, reverb=.4, lowpass=3600, gain=.35),
    profile('27_ventilador_leve', noise='fan', snr=25),
    profile('28_ventilador_forte', noise='fan', snr=15),
    profile('29_chiado_branco', noise='white', snr=20),
    profile('30_ruido_rosa', noise='pink', snr=20),
    profile('31_zumbido_ambiente', noise='hum', snr=18),
    profile('32_vento', noise='wind', snr=18),
    profile('33_chuva', noise='rain', snr=20),
    profile('34_cliques', noise='clicks', snr=22),
    profile('35_rapido_ventilador', speed=1.30, noise='fan', snr=15),
    profile('36_lento_chuva', speed=.85, noise='rain', snr=20, reverb=.18),
    profile('37_grave_ruido_rosa', pitch=-1.5, noise='pink', snr=15),
    profile('38_agudo_ventilador', pitch=1.5, noise='fan', snr=20),
    profile('39_distante_zumbido', reverb=.4, gain=.35, noise='hum', snr=20),
    profile('40_radio_leve', bandpass=(300, 3400), noise='white', snr=25),
    profile('41_robotico', ring=80, ring_mix=.35),
    profile('42_robotico_lento', speed=.85, ring=65, ring_mix=.45),
    profile('43_robotico_rapido_ruido', speed=1.30, ring=100, ring_mix=.4, noise='fan', snr=20),
    profile('44_metalico', chorus=True, ring=140, ring_mix=.3),
    profile('45_telefone_digital', bandpass=(350, 3000), bits=8, telephone=True),
    profile('46_radio_am', bandpass=(400, 2800), drive=2, noise='white', snr=15),
    profile('47_megafone', bandpass=(450, 2800), drive=3, reverb=.18),
    profile('48_sintetizado_grave', pitch=-5, ring=60, ring_mix=.3),
    profile('49_sintetizado_agudo', pitch=5, chorus=True),
    profile('50_lento_distorcido', speed=.85, bits=6, ring=90, ring_mix=.25),
]
for number, spec in enumerate(PROFILES):
    spec['family'] = 'naturais' if number < 40 else 'experimentais'


def sha(data: bytes) -> str:
    """Return the SHA-256 used to verify inputs and resume only matching generated data."""
    return hashlib.sha256(data).hexdigest()


def atomic(path: Path, data: bytes) -> None:
    """Write alongside the destination and replace it once the complete data is available."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_bytes(data)
    temporary.replace(path)


def read_pcm(raw: bytes) -> NDArray[np.float32]:
    """Decode a bounded non-silent mono WAV and resample it to the training rate."""
    with wave.open(io.BytesIO(raw), 'rb') as wav:
        if (wav.getnchannels(), wav.getsampwidth()) != (1, 2):
            raise ValueError('O original precisa ser WAV mono de 16 bits.')
        rate = wav.getframerate()
        pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype='<i2').astype(np.float32) / 32768
    if not .35 <= len(pcm) / rate <= 8.5 or np.max(abs(pcm)) < .005:
        raise ValueError('Original silencioso ou fora do limite de duração.')
    return soxr.resample(pcm, rate, RATE, quality='HQ') if rate != RATE else pcm


def encode_wav(pcm: NDArray[np.float64]) -> bytes:
    """Encode normalized samples as mono 16 kHz PCM16 WAV."""
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as wav:
        wav.setparams((1, 2, RATE, 0, 'NONE', 'not compressed'))
        wav.writeframes(np.rint(pcm * 32768).astype('<i2').tobytes())
    return buffer.getvalue()


def filtered(x: NDArray[np.float64], cutoff: float | tuple[float, float], kind: str = 'lowpass') -> NDArray[np.float64]:
    """Apply a second-order filter with cutoff frequencies in Hz."""
    return np.asarray(sosfilt(butter(2, cutoff, btype=kind, fs=RATE, output='sos'), x), dtype=np.float64)


def active_rms(x: NDArray[np.float64]) -> float:
    """Estimate speech energy from active 20 ms blocks so leading and trailing silence do not set noise gain."""
    frames = np.pad(x, (0, (-len(x)) % 320)).reshape(-1, 320)
    power = np.mean(frames ** 2, axis=1)
    selected = power[power > max(float(power.max()) * .01, 1e-12)]
    return float(np.sqrt(np.mean(selected))) if len(selected) else 0.0


def background(kind: str, size: int, rng: np.random.Generator) -> NDArray[np.float64]:
    """Synthesize the selected noise process for exactly the requested number of samples."""
    white = rng.normal(size=size)
    t = np.arange(size) / RATE
    if kind == 'white':
        return white
    if kind == 'pink':
        spectrum = np.fft.rfft(white)
        spectrum /= np.sqrt(np.maximum(1, np.arange(len(spectrum))))
        spectrum[0] = 0
        return np.fft.irfft(spectrum, n=size)
    if kind == 'fan':
        return np.asarray(filtered(white, 650) + .12 * np.sin(2*np.pi*120*t) * (1 + .15*np.sin(2*np.pi*4*t)), dtype=np.float64)
    if kind == 'hum':
        return np.asarray(.15*filtered(white, 1200) + sum(np.sin(2*np.pi*60*h*t) / h for h in range(1, 5)), dtype=np.float64)
    if kind == 'wind':
        return np.asarray(filtered(white, 180) * (.65 + .35*np.sin(2*np.pi*.7*t + rng.uniform(0, 6))), dtype=np.float64)
    if kind == 'rain':
        return np.asarray(filtered(white, 900, 'highpass') * (.8 + .2*np.sin(2*np.pi*7*t)), dtype=np.float64)
    if kind == 'clicks':
        impulses = np.zeros(size)
        positions = rng.integers(0, size, size=max(1, int(size/RATE*6)))
        impulses[positions] = rng.uniform(-1, 1, len(positions))
        kernel = np.exp(-np.arange(160)/22) * np.cos(np.arange(160)*.9)
        return np.asarray(fftconvolve(impulses, kernel)[:size] + white*.002, dtype=np.float64)
    raise ValueError('Ruído desconhecido: ' + kind)


def reverberate(x: NDArray[np.float64], decay: float, rng: np.random.Generator) -> NDArray[np.float64]:
    """Convolve with a seeded room response and retain the full decay tail."""
    size = int(decay*RATE)
    tail = rng.normal(size=size) * np.exp(-6.91*np.arange(size)/(decay*RATE))
    tail[:int(.012*RATE)] = 0
    tail = filtered(tail, 2600)
    tail *= .2/(np.linalg.norm(tail) + 1e-12)
    for delay, level in zip(rng.uniform(.015, min(.1, decay*.7), 5), (.16, .12, .08, .05, .03)):
        tail[int(delay*RATE)] += level
    tail[0] = 1
    return np.asarray(fftconvolve(x, tail), dtype=np.float64)


def transform(
    base: NDArray[np.float32], spec: Variant, rng: np.random.Generator,
) -> tuple[NDArray[np.float64], dict[str, float | None]]:
    """Apply a profile and return normalized audio with the sampled gain, noise and padding metadata."""
    x = base.astype(np.float64).copy()
    if 'lowpass' in spec:
        x = filtered(x, spec['lowpass'])
    if 'bandpass' in spec:
        x = filtered(x, spec['bandpass'], 'bandpass')
    if spec.get('telephone'):
        x = soxr.resample(soxr.resample(x, RATE, 8000), 8000, RATE)
    if spec.get('chorus'):
        x = np.pad(x, (0, int(.03*RATE)))
        positions = np.arange(len(x))
        delay = RATE*(.012 + .004*np.sin(2*np.pi*.8*positions/RATE))
        x = .75*x + .25*np.interp(positions-delay, positions, x, left=0, right=0)
    if 'ring' in spec:
        modulated = x*np.cos(2*np.pi*spec['ring']*np.arange(len(x))/RATE)
        x = x*(1-spec['ring_mix']) + modulated*spec['ring_mix']
    if 'bits' in spec:
        scale = (2**(spec['bits']-1)-1)/max(np.max(abs(x)), 1e-9)
        x = .35*x + .65*np.rint(x*scale)/scale
    if 'drive' in spec:
        x = np.tanh(x*spec['drive'])/np.tanh(spec['drive'])
    if 'reverb' in spec:
        x = reverberate(x, spec['reverb'], rng)
    gain = spec.get('gain', 1)*rng.uniform(.92, 1.08)
    x *= gain
    snr = None
    if 'noise' in spec:
        snr = spec['snr'] + rng.uniform(-2, 2)
        noise = background(spec['noise'], len(x), rng)
        noise *= active_rms(x)/(np.sqrt(np.mean(noise**2)) + 1e-12) * 10**(-snr/20)
        x += noise
    # Never crop speech or the reverberation tail. Keep varied, short margins.
    leading, trailing = int(rng.uniform(.06, .17)*RATE), int(rng.uniform(.12, .23)*RATE)
    x = np.pad(x, (leading, trailing))
    peak = float(np.max(abs(x)))
    attenuation = min(1., .94/max(peak, 1e-12))
    x *= attenuation
    if not np.isfinite(x).all() or not .35 <= len(x)/RATE <= 10 or np.max(abs(x)) < .001:
        raise ValueError('Variação inválida: silêncio, duração ou valores numéricos.')
    return x, dict(gain=round(gain, 6), snr_db=None if snr is None else round(snr, 3),
                   safety_attenuation=round(attenuation, 6), leading_samples=leading, trailing_samples=trailing)


def voice_splits(samples: Sequence[dict[str, str]], seed: int) -> dict[str, str]:
    """Assign whole speakers to seeded train, validation and test splits so their variants cannot leak between sets."""
    split = {}
    rng = np.random.default_rng(seed)
    for gender in sorted({s['gender'] for s in samples}):
        voices = sorted({s['voice_id'] for s in samples if s['gender'] == gender})
        rng.shuffle(voices)
        test = max(1, round(len(voices)*.1))
        validation = max(1, round(len(voices)*.1))
        for index, voice in enumerate(voices):
            split[voice] = 'test' if index < test else 'validation' if index < test+validation else 'train'
    return split


def process_source(job: tuple[str, str, dict[str, str], str, int, str]) -> tuple[str, int, bool]:
    """Verify a source, render its variants or reuse a matching record, and return ID, count and cache status."""
    source_path, output_path, entry, split, seed, fingerprint = job
    source_dir, out_dir = Path(source_path), Path(output_path)
    source_id = entry['file'].split('_', 1)[0]
    raw_path = (source_dir/entry['original']).resolve()
    if not raw_path.is_relative_to(source_dir.resolve()):
        raise ValueError('Original fora da pasta de origem.')
    raw = raw_path.read_bytes()
    if sha(raw) != entry['original_sha256']:
        raise ValueError('O original mudou: ' + source_id)
    index_path = out_dir/'.records'/(source_id+'.json')
    if index_path.exists():
        saved = json.loads(index_path.read_text())
        if saved['fingerprint'] != fingerprint or saved['source_sha256'] != sha(raw):
            raise ValueError('Configuração ou origem mudou. Use outra pasta de saída.')
        if all((out_dir/r['file']).is_file() and sha((out_dir/r['file']).read_bytes()) == r['sha256'] for r in saved['records']):
            return source_id, len(saved['records']), True
    pcm = read_pcm(raw)
    if np.max(abs(pcm)) > .85:
        pcm *= .85/np.max(abs(pcm))
    pitches: dict[float, NDArray[np.float32]] = {0: pcm}
    stretched = {}
    records = []
    for index, spec in enumerate(PROFILES):
        variant_seed = seed + int(source_id)*100 + index
        rng = np.random.default_rng(variant_seed)
        pitch, speed = spec.get('pitch', 0), spec.get('speed', 1)
        if pitch not in pitches:
            pitches[pitch] = librosa.effects.pitch_shift(pcm, sr=RATE, n_steps=pitch, n_fft=1024, hop_length=256)
        key = (pitch, speed)
        if key not in stretched:
            stretched[key] = (pitches[pitch] if speed == 1 else
                              librosa.effects.time_stretch(pitches[pitch], rate=speed, n_fft=1024, hop_length=256))
        output, applied = transform(stretched[key], spec, rng)
        raw_output = encode_wav(output)
        relative = Path(spec['family'])/spec['name']/(source_id+'.wav')
        atomic(out_dir/relative, raw_output)
        records.append(dict(file=relative.as_posix(), source_id=source_id, source_file=entry['file'],
                            source_sha256=sha(raw), voice_id=entry['voice_id'], voice_name=entry['voice_name'],
                            gender=entry['gender'], source_emotion=entry['emotion_requested'],
                            profile=spec['name'], family=spec['family'], suggested_split=split,
                            seed=variant_seed, applied=applied, duration_s=round(len(output)/RATE, 6),
                            peak_dbfs=round(float(20*np.log10(np.max(abs(output)))), 3),
                            bytes=len(raw_output), sha256=sha(raw_output), pronunciation_reviewed=False))
    atomic(index_path, json.dumps(dict(fingerprint=fingerprint, source_sha256=sha(raw), records=records), ensure_ascii=False).encode())
    return source_id, len(records), False


def main() -> None:
    """Validate the dataset and resume a bounded pool of deterministic augmentation jobs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT/'data/xupon-1000-variacoes')
    parser.add_argument('--output', type=Path, default=ROOT/'data/xupon-50000-variacoes')
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--limit-sources', type=int)
    parser.add_argument('--seed', type=int, default=26112450)
    args = parser.parse_args()
    if args.workers < 1 or args.workers > 8:
        parser.error('--workers deve ser de 1 a 8')
    if args.limit_sources is not None and args.limit_sources < 1:
        parser.error('--limit-sources deve ser positivo')
    source, output = args.source.resolve(), args.output.resolve()
    if source == output or source.is_relative_to(output):
        parser.error('Use uma pasta de saída separada da origem.')
    samples = json.loads((source/'manifest.json').read_text())['samples']
    splits = voice_splits(samples, args.seed)
    settings = dict(version=1, script_sha256=sha(Path(__file__).read_bytes()), profiles=PROFILES,
                    source_manifest_sha256=sha((source/'manifest.json').read_bytes()), seed=args.seed,
                    librosa=librosa.__version__, numpy=np.__version__, rate=RATE)
    fingerprint = sha(json.dumps(settings, sort_keys=True).encode())
    settings['fingerprint'] = fingerprint
    output.mkdir(parents=True, exist_ok=True)
    config_path = output/'config.json'
    if config_path.exists() and json.loads(config_path.read_text()).get('fingerprint') != fingerprint:
        raise ValueError('A pasta já pertence a outra configuração. Use outra pasta de saída.')
    atomic(config_path, (json.dumps(settings, ensure_ascii=False, indent=2)+'\n').encode())
    atomic(output/'split_by_voice.json', (json.dumps(splits, indent=2)+'\n').encode())
    selected = samples[:args.limit_sources] if args.limit_sources else samples
    jobs = iter((str(source), str(output), s, splits[s['voice_id']], args.seed, fingerprint) for s in selected)
    # Compile the phase vocoder once before forking the bounded worker pool.
    librosa.effects.time_stretch(np.sin(np.arange(RATE, dtype=np.float32)*.1), rate=1.15, n_fft=1024, hop_length=256)
    completed = 0
    method = 'fork' if os.name == 'posix' else 'spawn'
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context(method)) as pool:
        active = {}
        def submit() -> None:
            """Submit the next source when a worker is free to bound pending work."""
            job = next(jobs, None)
            if job is not None:
                active[pool.submit(process_source, job)] = job[2]['file']
        for _ in range(args.workers):
            submit()
        failure = None
        while active:
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                name = active.pop(future)
                try:
                    source_id, count, cached = future.result()
                    completed += count
                    if completed % 500 == 0 or len(selected) <= 10:
                        print(f'{completed}/{len(selected)*50} · origem {source_id}' + (' · reutilizada' if cached else ''), flush=True)
                except Exception as error:
                    failure = RuntimeError(f'{name}: {error}')
                if failure is None:
                    submit()
        if failure is not None:
            raise failure
    manifest = output/'manifest.jsonl'
    temporary = manifest.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as handle:
        for entry in selected:
            source_id = entry['file'].split('_', 1)[0]
            for record in json.loads((output/'.records'/(source_id+'.json')).read_text())['records']:
                handle.write(json.dumps(record, ensure_ascii=False, separators=(',', ':'))+'\n')
    temporary.replace(manifest)
    print(f'Concluído: {completed} arquivos em {output}', flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        raise SystemExit(str(error)) from None
