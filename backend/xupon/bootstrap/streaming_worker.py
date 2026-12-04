"""Compose the streaming worker around the native audio host."""

from __future__ import annotations

import asyncio
import contextlib
import queue

from xupon.adapters.wake_word.openwakeword.scorer import (
    load_model,
    predict_frame,
    reset_model,
)
from xupon.bootstrap.calendar import calendar_service
from xupon.bootstrap.cli import WorkerOptions
from xupon.bootstrap.protocol import WorkerCommand, emit, start_input
from xupon.bootstrap.cue_voice import playback_bank
from xupon.bootstrap.providers import Providers
from xupon.bootstrap.regional import message as localized
from xupon.bootstrap.reminders import notification_settings, reminder_scheduler
from xupon.bootstrap.tools import start_research
from xupon.voice_interaction.capture.frames import AudioFrames
from xupon.voice_interaction.wake_word.policy import WakePolicy


def listen_streaming(args: WorkerOptions) -> None:
    """Drive the duplex audio host and close streaming resources when the terminal exits."""
    from xupon.adapters.audio.windows_host.client import AudioHost
    from xupon.voice_interaction.turns.pipeline import Conversation

    model, issue = load_model(args.model, getattr(args, "wake_extractors", None))
    commands: queue.Queue[WorkerCommand] = queue.Queue(maxsize=32)
    from xupon.features.calendar.service import CalendarBrowser

    calendar_browser = CalendarBrowser(emit, calendar_service())
    from xupon.features.reminders.settings import NtfySettingsWorker

    ntfy_settings = NtfySettingsWorker(emit, notification_settings)
    start_input(commands, calendar_browser.submit, ntfy_settings.submit)
    conversation = api = research = frames = reminders = None
    answers = voice = None
    with AudioHost() as host, contextlib.ExitStack() as lifecycle:
        try:
            if not args.no_transcription:
                providers = Providers.from_config()
                api = providers.recognizer(
                    project=args.cloud_project, streaming=True, emit=emit
                )
                research = None if args.no_answer else start_research()
                answers = (
                    None
                    if args.no_answer
                    else providers.reply_generator(
                        streaming=True,
                        project=args.cloud_project,
                        voice_enabled=not args.no_voice,
                        research=research,
                    )
                )
                voice = (
                    None
                    if args.no_answer or args.no_voice
                    else providers.synthesizer(
                        streaming=True, lifecycle=lifecycle, emit=emit
                    )
                )
                conversation = Conversation(
                    emit,
                    host,
                    api,
                    answers,
                    voice,
                    playback_bank(voice, providers.settings) if voice else None,
                    speaker_api=providers.speaker_identifier(),
                )
                if answers:
                    from xupon.features.reminders.scheduler import ReminderWorker

                    reminders = ReminderWorker(emit, reminder_scheduler())
                    emit("text_ready")
                emit(
                    "speech_ready",
                    provider=api.provider,
                    model=api.model,
                    project=getattr(answers, "project", None),
                    issue=None,
                )
                if conversation.transcriber.turn_detector_issue:
                    emit(
                        "notice",
                        message=conversation.transcriber.turn_detector_issue,
                        error=False,
                    )
            emit(
                "pipeline_ready",
                streaming=conversation is not None,
                barge_in=host.supports_barge_in,
                output_device=host.output_name,
            )
            emit(
                "ready",
                device=host.name,
                model_loaded=model is not None,
                model_issue=issue,
            )
            frames = AudioFrames(
                host.sample_rate, clean_audio=args.denoise and not args.raw_audio
            )
            generation = host.generation
            last_barge_in = host.supports_barge_in
            sequence = 0
            was_waiting = host.waiting
            detector = WakePolicy(
                args.threshold, args.confirm_frames, args.cooldown_ms, emit
            )
            detector.settings()
            offline_turn = 0
            wake_suppressed = False
            stopping = False
            while not stopping:
                if conversation:
                    conversation.poll()
                while not commands.empty():
                    command = commands.get_nowait()
                    if command["command"] == "shutdown":
                        stopping = True
                        break
                    if command["command"] == "adjust_threshold":
                        detector.adjust(command["increase"])
                    if conversation:
                        if command["command"] == "new_session":
                            conversation.reset_context()
                        elif command["command"] == "stop_speaking":
                            conversation.stop_voice()
                        elif command["command"] == "waiting_chime":
                            conversation.chime(command["id"], command["reason"])
                        elif command[
                            "command"
                        ] == "submit_text" and not conversation.submit_text(
                            command["text"]
                        ):
                            emit(
                                "notice",
                                message=localized("worker.text_unavailable"),
                                error=True,
                            )
                if stopping:
                    break
                samples = host.read()
                if host.supports_barge_in != last_barge_in:
                    last_barge_in = host.supports_barge_in
                    emit(
                        "pipeline_ready",
                        streaming=conversation is not None,
                        barge_in=host.supports_barge_in,
                        output_device=host.output_name,
                    )
                if host.waiting != was_waiting:
                    was_waiting = host.waiting
                    if was_waiting and conversation:
                        conversation.input_lost()
                    emit(
                        "microphone_state",
                        recovering=was_waiting,
                        device=host.name,
                        message=localized(
                            "worker.reconnecting_to_the_default_windows_devices"
                        )
                        if was_waiting
                        else "",
                    )
                if generation != host.generation:
                    detector.reset()
                    generation = host.generation
                    if conversation:
                        conversation.input_lost()
                    frames.close()
                    frames = AudioFrames(
                        host.sample_rate,
                        clean_audio=args.denoise and not args.raw_audio,
                    )
                    if model:
                        reset_model(model)
                    emit(
                        "pipeline_ready",
                        streaming=conversation is not None,
                        barge_in=host.supports_barge_in,
                        output_device=host.output_name,
                    )
                    emit(
                        "microphone_state",
                        recovering=host.waiting,
                        device=host.name,
                        message=localized(
                            "worker.reconnecting_to_the_default_windows_devices"
                        )
                        if host.waiting
                        else "",
                    )
                if samples is None:
                    continue
                for frame in frames.push(samples):
                    sequence += 1
                    suppressed = bool(conversation and conversation.suppress_wake)
                    if wake_suppressed and not suppressed and model:
                        reset_model(model)
                    wake_suppressed = suppressed
                    active_model = None if suppressed else model
                    level_db, score = predict_frame(active_model, frame)
                    emit("frame", level_db=level_db, score=score, sequence=sequence)
                    prior_turn = conversation.id if conversation else None
                    if conversation:
                        conversation.feed(
                            sequence, frame.astype("<i2", copy=False).tobytes()
                        )
                    if (
                        model is not None
                        and detector.update(score)
                        and (not conversation or conversation.id == prior_turn)
                    ):
                        if conversation:
                            if conversation.wake(sequence):
                                reset_model(model)
                        else:
                            offline_turn += 1
                            emit("turn_started", id=offline_turn, trigger="wake")

        finally:
            with contextlib.ExitStack() as cleanup:
                if reminders:
                    cleanup.callback(reminders.close)
                cleanup.callback(calendar_browser.close)
                cleanup.callback(ntfy_settings.close)
                if research:
                    cleanup.callback(research.close)
                if frames:
                    cleanup.callback(frames.close)
                if conversation:
                    cleanup.callback(conversation.close)
                else:
                    if api:
                        cleanup.callback(api.close)
                    for client in (answers, voice):
                        if client:
                            cleanup.callback(asyncio.run, client.aclose())
    emit("stopped")
