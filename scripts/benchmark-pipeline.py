#!/usr/bin/env python3
"""Measure writer-to-audio delivery for the Gemini and ElevenLabs transports.

The preview lists questions and projected requests. --live sends each question once
per transport using the configured accounts. Use evaluate-routing.py for routed turns.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, TypedDict

if TYPE_CHECKING:
    from xupon.adapters.tts.elevenlabs.streaming import ElevenStreamingVoice
    from xupon.adapters.llm.gemini.text import GeminiTextWriter
    from xupon.adapters.llm.gemini.answers import GoogleAnswers
    from xupon.adapters.tts.elevenlabs.voice import ElevenLabsVoice

import argparse
import asyncio
import hashlib
import io
import json
import os
import statistics
import sys
import threading
import time
import wave
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from datetime import datetime, timezone
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("XUPON_ROOT") or CHECKOUT).expanduser().resolve()
sys.path.insert(0, str(CHECKOUT / "backend"))

PORTUGUESE_QUESTIONS = (
    "Quanto é dois mais três?",
    "Qual é a capital do Brasil?",
    "Quantos lados tem um triângulo?",
    "O que significa CPU?",
    "Quanto é nove vezes sete?",
    "Qual planeta é conhecido como planeta vermelho?",
    "Quantos centímetros tem um metro?",
    "Qual é o contrário de quente?",
    "O que é uma variável em programação?",
    "Quanto é cem dividido por quatro?",
    "Qual é a capital da França?",
    "Quantos dias tem uma semana?",
    "Para que serve um comentário no código?",
    "Quanto é quinze menos seis?",
    "Qual é o maior oceano da Terra?",
    "O que faz uma função em programação?",
    "Quantos segundos tem um minuto?",
    "Quanto é a metade de oitenta?",
    "Qual é o plural de animal?",
    "O que significa HTML?",
    "Quanto é seis ao quadrado?",
    "Qual é o satélite natural da Terra?",
    "Para que serve um teste de software?",
    "Quantos meses tem um ano?",
    "Quanto é dezoito mais vinte e dois?",
    "Qual é o contrário de entrar?",
    "O que é uma lista em programação?",
    "Quanto é cinquenta por cento de duzentos?",
    "Qual é a capital de Portugal?",
    "O que é um bug em um programa?",
)


ENGLISH_QUESTIONS = (
    "What is two plus three?", "What is the capital of Brazil?", "How many sides does a triangle have?",
    "What does CPU stand for?", "What is nine times seven?", "Which planet is known as the red planet?",
    "How many centimeters are in a meter?", "What is the opposite of hot?", "What is a variable in programming?",
    "What is one hundred divided by four?", "What is the capital of France?", "How many days are in a week?",
    "What is a code comment for?", "What is fifteen minus six?", "What is the largest ocean on Earth?",
    "What does a function do in programming?", "How many seconds are in a minute?", "What is half of eighty?",
    "What is the plural of animal?", "What does HTML stand for?", "What is six squared?",
    "What is Earth's natural satellite?", "What is a software test for?", "How many months are in a year?",
    "What is eighteen plus twenty-two?", "What is the opposite of entering?", "What is a list in programming?",
    "What is fifty percent of two hundred?", "What is the capital of Portugal?", "What is a software bug?",
)


def questions() -> tuple[tuple[str, ...], str]:
    """Select bounded prompts and the response-length instruction for the configured speech language."""
    from xupon.bootstrap.regional import regional
    if regional().speech_catalog == "pt-BR":
        return PORTUGUESE_QUESTIONS, "Responda em no máximo uma frase curta."
    return ENGLISH_QUESTIONS, "Answer in one short sentence."


class Measurement(TypedDict, total=False):
    """A successful timing record or a failed attempt. Durations use the units named in each key."""

    ok: bool
    first_text_ms: float
    first_audio_delivery_ms: float
    complete_ms: float
    audio_duration_s: float
    answer_characters: int
    answer: str
    audio_file: str
    audio_bytes: int
    audio_chunks: int
    transport: str
    usage: dict[str, int]
    fallback_reason: str
    error: str
    error_type: str


class Case(TypedDict, total=False):
    """One question with its two independently recorded delivery modes."""

    order: tuple[str, str]
    index: int
    question: str
    legacy: Measurement
    streaming: Measurement


class Report(TypedDict, total=False):
    """Incremental benchmark file with configuration, paired measurements and summary."""

    started_at: str
    finished_at: str
    requested_pairs: int
    status: str
    metric: str
    exclusions: list[str]
    order: str
    concurrency: str
    project: str
    llm_model: str
    voice: dict[str, object]
    voice_fingerprint: str
    auth_source: str
    auth_warmup_ms: float
    cases: list[Case]
    summary: dict[str, object]


def percentile(values: Sequence[float], fraction: float) -> float:
    """Interpolate a percentile from the ordered measurements at a fraction between zero and one."""
    values = sorted(values)
    index = (len(values) - 1) * fraction
    low = int(index)
    high = min(low + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (index - low)


def summarize(rows: Sequence[Case]) -> dict[str, object]:
    """Compute paired latency statistics only for cases that completed in both modes."""
    pairs = [row for row in rows if row.get("legacy", {}).get("ok") and row.get("streaming", {}).get("ok")]
    result: dict[str, object] = {"complete_pairs": len(pairs)}
    for mode in ("legacy", "streaming"):
        values = [row[mode]["first_audio_delivery_ms"] for row in pairs]
        if values:
            result[mode] = {
                "p50_first_audio_delivery_ms": round(statistics.median(values), 2),
                "p95_first_audio_delivery_ms": round(percentile(values, .95), 2),
                "mean_first_audio_delivery_ms": round(statistics.mean(values), 2),
                "p50_complete_ms": round(statistics.median(row[mode]["complete_ms"] for row in pairs), 2),
                "mean_audio_duration_s": round(statistics.mean(row[mode]["audio_duration_s"] for row in pairs), 3),
            }
    if pairs:
        result["median_paired_delivery_reduction_pct"] = round(statistics.median(
            (row["legacy"]["first_audio_delivery_ms"] - row["streaming"]["first_audio_delivery_ms"])
            * 100 / row["legacy"]["first_audio_delivery_ms"] for row in pairs), 2)
    return result


def write_report(path: Path, report: Report) -> None:
    """Recompute the paired summary and atomically replace the incremental benchmark report."""
    path.parent.mkdir(parents=True, exist_ok=True)
    report["summary"] = summarize(report["cases"])
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def safe_error(error: Exception) -> str:
    """Keep only locally authored provider errors in the report."""
    from xupon.adapters.auth.google.credentials import CloudAuthError
    from xupon.conversation.ports import AnswerError
    from xupon.voice_interaction.speech_output.ports import VoiceError
    if isinstance(error, (AnswerError, CloudAuthError, VoiceError)):
        return str(error)
    return "Benchmark failed. Requests are sent once."


async def legacy_case(question: str, answers: GoogleAnswers, voice: ElevenLabsVoice) -> tuple[Measurement, bytes]:
    """Measure complete batch delivery and return the heard text, timings and WAV bytes."""
    from xupon.voice_interaction.speech_output.reactions import prepare_speech
    started = time.monotonic()
    text, _ = await asyncio.to_thread(answers.generate, question, threading.Event())
    text_at = time.monotonic()
    audio = await asyncio.to_thread(voice.synthesize, text, threading.Event())
    audio_at = time.monotonic()
    with wave.open(io.BytesIO(audio), "rb") as reader:
        duration = reader.getnframes() / reader.getframerate()
    visible, _ = prepare_speech(text)
    return dict(ok=True, first_text_ms=round((text_at - started) * 1000, 2),
                first_audio_delivery_ms=round((audio_at - started) * 1000, 2),
                complete_ms=round((audio_at - started) * 1000, 2), audio_duration_s=round(duration, 3),
                answer_characters=len(visible), answer=visible, audio_bytes=len(audio),
                transport="http-complete-wav"), audio


async def streaming_case(question: str, answers: GeminiTextWriter, voice: ElevenStreamingVoice) -> tuple[Measurement, bytes]:
    """Measure first text, first PCM and stream completion while collecting a comparable WAV."""
    from xupon.voice_interaction.speech_output.reactions import IncrementalSpeechParser
    parser = IncrementalSpeechParser()
    started = time.monotonic()
    first_text = first_audio = None
    chunks = 0
    pcm = bytearray()
    text_queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=64)

    async def generate() -> None:
        """Produce synthesis-ready fragments and signal text completion unless the producer was cancelled."""
        nonlocal first_text
        try:
            async with aclosing(answers.write(question, ())) as stream:
                async for delta in stream:
                    if first_text is None:
                        first_text = time.monotonic()
                    _, speech = parser.feed(delta)
                    if speech:
                        await text_queue.put(speech)
            _, speech = parser.finish()
            if speech:
                await text_queue.put(speech)
        finally:
            if (task := asyncio.current_task()) is not None and not task.cancelling():
                await text_queue.put(None)

    async def text_stream() -> AsyncGenerator[str, None]:
        """Yield queued fragments until generation signals the end of the reply."""
        while True:
            text = await text_queue.get()
            if text is None:
                return
            yield text

    producer = asyncio.create_task(generate())
    try:
        async with aclosing(voice.stream(text_stream())) as stream:
            async for audio in stream:
                if first_audio is None:
                    first_audio = time.monotonic()
                pcm.extend(audio)
                chunks += 1
        await producer
        finished = time.monotonic()
        if first_audio is None or first_text is None:
            raise RuntimeError("Incomplete streaming benchmark")
        target = io.BytesIO()
        with wave.open(target, "wb") as writer:
            writer.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            writer.writeframes(pcm)
        return dict(ok=True, first_text_ms=round((first_text - started) * 1000, 2),
                    first_audio_delivery_ms=round((first_audio - started) * 1000, 2),
                    complete_ms=round((finished - started) * 1000, 2), audio_duration_s=round(len(pcm) / 48000, 3),
                    answer_characters=len(parser.visible_text), answer=parser.visible_text,
                    audio_bytes=len(pcm), audio_chunks=chunks, transport=voice.transport_used,
                    usage=answers.last_usage, fallback_reason=voice.fallback_reason), target.getvalue()
    finally:
        producer.cancel()
        await asyncio.gather(producer, return_exceptions=True)


async def run(args: argparse.Namespace) -> int:
    """Run alternating batch and streaming pairs and persist each attempt before advancing."""
    from xupon.adapters.auth.google.credentials import get_google_auth
    from xupon.adapters.llm.gemini.answers import MODEL, GoogleAnswers
    from xupon.adapters.llm.gemini.text import GeminiTextWriter
    from xupon.adapters.tts.elevenlabs.streaming import ElevenStreamingVoice
    from xupon.adapters.tts.elevenlabs.voice import ElevenLabsVoice, load_voice_config
    voice_config = load_voice_config()
    auth = get_google_auth()
    warmup = time.monotonic()
    await auth.token()
    warmup_ms = round((time.monotonic() - warmup) * 1000, 2)
    legacy_answers = GoogleAnswers()
    legacy_voice = ElevenLabsVoice()
    streaming_answers = GeminiTextWriter(legacy_answers.project, auth=auth)
    streaming_voice = ElevenStreamingVoice()
    profile: dict[str, object] = {key: value for key, value in voice_config.items()
                                  if key in {"provider", "voice_id", "model", "language_code", "stability", "base_direction"}}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = Path(args.output) if args.output else ROOT / "logs" / f"benchmark-pipeline-{stamp}.json"
    if output.exists():
        raise RuntimeError("The output file already exists. Choose a new path.")
    report: Report = dict(
        started_at=datetime.now(timezone.utc).isoformat(), requested_pairs=args.count, status="running",
        metric="Audio delivery to client, not audible output or end-to-end speech latency",
        exclusions=["microphone", "STT", "endpoint detection", "intent routing", "tools", "native player", "presets", "history"],
        order="alternating legacy/streaming first for each pair", concurrency="one architecture at a time",
        project=legacy_answers.project, llm_model=MODEL, voice=profile,
        voice_fingerprint=hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest(),
        auth_source=auth.source, auth_warmup_ms=warmup_ms, cases=[],
    )
    write_report(output, report)
    print(f"Live benchmark for {args.count} pairs. Output: {output}", flush=True)
    try:
        prompts, instruction = questions()
        for index, question in enumerate(prompts[:args.count], 1):
            prompt = f"{question} {instruction}"
            row: Case = {"index": index, "question": question}
            report["cases"].append(row)
            modes: tuple[Literal["legacy", "streaming"], Literal["legacy", "streaming"]] = ("legacy", "streaming") if index % 2 else ("streaming", "legacy")
            row["order"] = modes
            for mode in modes:
                try:
                    if mode == "legacy":
                        metrics, audio = await legacy_case(prompt, legacy_answers, legacy_voice)
                    else:
                        metrics, audio = await streaming_case(prompt, streaming_answers, streaming_voice)
                    row[mode] = metrics
                    if args.save_audio and index <= args.save_audio:
                        audio_path = output.parent / (output.stem + f"-{index:02}-{mode}.wav")
                        audio_path.write_bytes(audio)
                        metrics["audio_file"] = audio_path.name
                except Exception as error:
                    row[mode] = dict(ok=False, error=safe_error(error), error_type=type(error).__name__)
                    report["status"] = "stopped_on_error"
                    write_report(output, report)
                    print(f"Stopped at pair {index}, {mode}: {row[mode]['error']}", flush=True)
                    return 1
                write_report(output, report)
            if index == 1 or index % 5 == 0 or index == args.count:
                print(f"{index}/{args.count} pairs: latest legacy {row['legacy']['first_audio_delivery_ms']:.0f}ms; "
                      f"streaming {row['streaming']['first_audio_delivery_ms']:.0f}ms", flush=True)
        report["status"] = "complete"
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        write_report(output, report)
        print(json.dumps(report["summary"], ensure_ascii=False, indent=2), flush=True)
        print(f"Result: {output}", flush=True)
        return 0
    finally:
        await streaming_answers.aclose()
        await streaming_voice.aclose()
        auth.close()


def main() -> int:
    """Parse explicit live-run options and return a process status for success, cancellation or failure."""
    os.chdir(ROOT)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=30, choices=range(1, 31), metavar="1..30")
    parser.add_argument("--live", action="store_true", help="Send live requests using the configured paid providers")
    parser.add_argument("--output", help="Write JSON results to a new path")
    parser.add_argument("--save-audio", type=int, default=0, choices=range(0, 4), metavar="0..3",
                        help="Save WAVs for the first N pairs")
    args = parser.parse_args()
    if not args.live:
        print(json.dumps(dict(dry_run=True, pairs=args.count, llm_requests=args.count * 2,
                              tts_turns=args.count * 2, audio_playback=False,
                              questions=list(questions()[0][:args.count]),
                              run=".venv/bin/python scripts/benchmark-pipeline.py --count 30 --live"),
                         ensure_ascii=False, indent=2))
        return 0
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("Benchmark interrupted. Completed results were saved to the JSON file.", file=sys.stderr)
        return 130
    except Exception as error:
        print(safe_error(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
