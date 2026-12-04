"""Start the selected audio pipeline and publish turn events over JSON Lines."""

from __future__ import annotations

import contextlib
import queue
import time
from typing import TYPE_CHECKING

from xupon.adapters.wake_word.openwakeword.scorer import (
    load_model,
    predict_frame,
    reset_model,
)
from xupon.bootstrap.calendar import calendar_service
from xupon.bootstrap.cli import WorkerOptions, audio_pipeline, run_worker
from xupon.bootstrap.legacy_services import (
    prepare_input,
    prepare_replies,
    prepare_voice,
    publish_identification,
    publish_question,
    reset_context,
)
from xupon.bootstrap.protocol import WorkerCommand, emit, start_input
from xupon.bootstrap.providers import Providers
from xupon.bootstrap.regional import message as localized
from xupon.bootstrap.reminders import notification_settings, reminder_scheduler
from xupon.bootstrap.tools import start_research
from xupon.conversation.legacy_memory import LegacyConversationMemory
from xupon.voice_interaction.capture.frames import AudioFrames
from xupon.voice_interaction.events import turn_fields
from xupon.voice_interaction.speech_input.ports import SpeechRecognizer
from xupon.voice_interaction.turns.input_updates import clean_question
from xupon.voice_interaction.wake_word.policy import WakePolicy

if TYPE_CHECKING:
    from xupon.conversation.legacy import AnswerWorker
    from xupon.features.people.identification import SpeakerWorker
    from xupon.voice_interaction.speech_input.transcription import CommandTranscriber
    from xupon.voice_interaction.speech_output.legacy import VoiceWorker


def listen_legacy(args: WorkerOptions) -> None:
    """Own batch-mode resources in one exit stack so partial startup releases earlier acquisitions."""
    with contextlib.ExitStack() as lifecycle:
        if not args.no_answer and not args.no_transcription:
            from xupon.features.reminders.scheduler import ReminderWorker

            lifecycle.callback(ReminderWorker(emit, reminder_scheduler()).close)
        return _listen_legacy(args, lifecycle)


def _listen_legacy(args: WorkerOptions, lifecycle: contextlib.ExitStack) -> None:
    """Coordinate capture, batch STT, reply generation, playback and keyboard commands."""
    from xupon.adapters.audio.portaudio.microphone import Microphone
    from xupon.voice_interaction.speech_output.reactions import prepare_speech

    shared = getattr(args, "wake_extractors", None)
    model, issue = (None, None) if args.text_only else load_model(args.model, shared)
    transcriber: CommandTranscriber | None = None
    speech_ready = False
    api: SpeechRecognizer | None = None
    answers: AnswerWorker | None = None
    voice: VoiceWorker | None = None
    speakers: SpeakerWorker | None = None
    context: LegacyConversationMemory | None = None
    project = None
    from xupon.features.people.registration import Interview

    interview = Interview(project=args.cloud_project)
    interview_next = False
    speaker_states: dict[int, dict[str, object]] = {}

    def publish_speaker(event: str, **raw_fields: object) -> None:
        """Attach identification updates to their original request before publishing them."""
        publish_identification(speaker_states, emit, event, **raw_fields)

    def publish_answer(event: str, **raw_fields: object) -> None:
        """Update memory and start batch synthesis only for the current completed answer."""
        fields = turn_fields(raw_fields)
        nonlocal interview_next
        if context and event in (
            "registration_started",
            "routed_reset",
            "secret_required",
        ):
            if not args.text_only or event == "routed_reset":
                context.apply_control(event, fields, interview)
                return
            if answers:
                answers.cancel()
            event = "answer"
            fields = turn_fields(
                dict(
                    id=fields["id"],
                    phase="error",
                    message=localized("worker.text_requires_voice"),
                )
            )
        if event == "answer" and fields.get("phase") == "done" and interview.step:
            interview_next = True
        speech_text = fields.get("text", "")
        if event == "answer" and context:
            if not context.record(fields["id"], fields.get("phase", ""), speech_text):
                return
        if event == "answer" and fields.get("phase") == "done":
            fields["text"], _ = prepare_speech(speech_text)
        emit(event, **fields)
        if context and event == "research":
            context.record_sources(fields)
        if voice and event == "research":
            if fields.get("phase") == "done":
                voice.note_research(fields["id"], "done", sources=fields.get("sources"))
            else:
                voice.note_research(fields["id"], fields.get("phase", ""))
        if voice and event == "answer":
            if fields.get("phase") == "generating":
                voice.begin(fields["id"])
            elif fields.get("phase") == "done":
                if speech_text.strip():
                    voice.start(fields["id"], speech_text)
                else:
                    voice.cancel(notify=True)
            elif fields.get("phase") == "error":
                voice.cancel(notify=True)

    def publish_transcription(event: str, **raw_fields: object) -> None:
        """Process local interviews, redact private text and send accepted utterances to the answer worker."""
        fields = turn_fields(raw_fields)
        nonlocal interview_next
        if event == "transcription" and answers and context:
            speaker = speaker_states.setdefault(
                fields["id"], {"phase": "idle", "speaker_id": ""}
            )
            reply = interview.transcription(
                fields,
                speaker,
                context.memory.active_session_id,
                emit,
                routed=context.routed,
            )
            if reply is not None:
                emit(event, **fields)
                if not reply:
                    return
                emit("answer", id=fields["id"], phase="done", text=reply)
                if voice:
                    voice.start(fields["id"], reply)
                interview_next = bool(interview.step)
                return
        if event == "speaker":
            publish_speaker(event, **fields)
            return
        original = fields.get("text", "")
        if event == "transcription" and fields.get("phase") == "done":
            fields["text"] = clean_question(original)
            identified = speaker_states.get(fields["id"])
            publish_question(fields, original, context, answers, emit, identified)
        else:
            emit(event, **fields)

    def activate_turn(request: int | None) -> None:
        """Retire the previous reply and bind its replacement when there is new input."""
        speaker_states.clear()
        if context and request is not None:
            context.activate(request, interrupted=bool(voice and voice.muted))
        if speakers:
            speakers.cancel()
        if voice:
            voice.cancel()
        if answers:
            answers.cancel()

    if not args.no_transcription:
        try:
            providers = Providers.from_config()
            from xupon.conversation.memory import from_config
            from xupon.voice_interaction.turns.pipeline import load_config

            context = LegacyConversationMemory(from_config(load_config()), emit)
            if not args.text_only:
                api, speakers, transcriber = prepare_input(
                    args,
                    providers,
                    lifecycle,
                    emit,
                    publish_transcription,
                    publish_speaker,
                    lambda i, pcm: interview.capture(
                        i, pcm, speakers.start if speakers else None
                    ),
                )
            if not args.no_answer:
                research = start_research()
                if research:
                    lifecycle.callback(research.close)
                calendar = calendar_service()
                answers, interview, project = prepare_replies(
                    args, providers, context, research, publish_answer, calendar
                )
                if not args.no_voice:
                    voice = prepare_voice(args, providers, lifecycle, emit)
            if api:
                speech_ready = True
                emit(
                    "speech_ready",
                    provider=api.provider,
                    model=api.model,
                    project=project,
                    issue=None,
                )
            if answers:
                emit("text_ready")
        except Exception as error:
            emit(
                "text_ready" if args.text_only else "speech_ready",
                provider=getattr(api, "provider", "STT"),
                project=None,
                issue=str(error),
            )
    commands: queue.Queue[WorkerCommand] = queue.Queue(maxsize=32)
    from xupon.features.calendar.service import CalendarBrowser

    calendar_browser = CalendarBrowser(emit, calendar_service())
    lifecycle.callback(calendar_browser.close)
    from xupon.features.reminders.settings import NtfySettingsWorker

    ntfy_settings = NtfySettingsWorker(emit, notification_settings)
    lifecycle.callback(ntfy_settings.close)

    start_input(commands, calendar_browser.submit, ntfy_settings.submit)

    def microphone_status(recovering: bool, message: str, device: str) -> None:
        """Report recovery and invalidate audio context across a device discontinuity."""
        emit("microphone_state", recovering=recovering, message=message, device=device)
        nonlocal interview_next
        if recovering and transcriber:
            if answers:
                answers.cancel()
            if interview.step and context is not None:
                emit("registration", id=context.request_id, prompt="")
                interview.reset()
                interview_next = False
            if context:
                context.interrupt(
                    discard=True, mark=context.generating or bool(voice and voice.muted)
                )
            transcriber.input_lost()
            if speakers:
                speakers.cancel()

    microphone = None if args.text_only else Microphone(args.device, microphone_status)
    frames = (
        AudioFrames(
            microphone.sample_rate, clean_audio=args.denoise and not args.raw_audio
        )
        if microphone
        else None
    )
    generation = 0
    detector = WakePolicy(args.threshold, args.confirm_frames, args.cooldown_ms, emit)
    detector.settings()
    turn_id = 0

    from xupon.voice_interaction.speech_output.chime import NotificationSound

    notification = NotificationSound() if transcriber else None
    with contextlib.ExitStack() as audio:
        for resource in (context, voice, answers, notification, microphone):
            if resource is not None:
                audio.callback(resource.close)
        if microphone:
            emit(
                "ready",
                device=microphone.name,
                model_loaded=model is not None,
                model_issue=issue,
            )
        try:
            sequence = 0
            was_muted = False
            while True:
                if context:
                    context.poll()
                if transcriber:
                    transcriber.poll()
                if speakers:
                    speakers.poll()
                if answers:
                    answers.poll()
                if voice:
                    voice.poll()
                if (
                    (interview_prompt := interview.poll_interpretation()) is not None
                    and context is not None
                    and context.request_id is not None
                ):
                    emit("registration", id=context.request_id, prompt=interview_prompt)
                    emit(
                        "answer",
                        id=context.request_id,
                        phase="done",
                        text=interview_prompt,
                    )
                    if voice:
                        voice.start(context.request_id, interview_prompt)
                    interview_next = True
                if (
                    interview_next
                    and context is not None
                    and transcriber is not None
                    and microphone is not None
                    and not microphone.waiting
                    and not transcriber.busy
                    and (not voice or (voice.request_id is None and not voice.muted))
                ):
                    interview_next = False
                    turn_id += 1
                    context.activate(turn_id)
                    speaker_states.clear()
                    emit("turn_started", id=turn_id, trigger="interview")
                    transcriber.start(turn_id, sequence)
                if notification and (message := notification.poll_error()):
                    emit("notice", message=message, error=True)
                if notification and (played := notification.poll_played()) is not None:
                    emit("chime_played", **played)
                while not commands.empty():
                    command = commands.get_nowait()
                    if command["command"] == "shutdown":
                        if voice:
                            voice.close()
                        emit("stopped")
                        return
                    if command["command"] == "stop_speaking" and voice:
                        if context:
                            context.interrupt()
                        voice.cancel(notify=True)
                    if command["command"] == "adjust_threshold":
                        detector.adjust(command["increase"])
                    if command["command"] == "new_session" and context:
                        activate_turn(None)
                        reset_context(context, interview, transcriber, turn_id)
                        interview_next = False
                    if command["command"] == "submit_text":
                        if not answers or not context or interview.step:
                            message = localized("worker.text_unavailable")
                            emit("notice", message=message, error=True)
                            continue
                        if transcriber:
                            transcriber.close()
                        turn_id += 1
                        activate_turn(turn_id)
                        emit("turn_started", id=turn_id, trigger="text")
                        text = command["text"].strip()
                        publish_question(
                            {"id": turn_id, "phase": "done", "text": text},
                            text,
                            context,
                            answers,
                            emit,
                            source="text",
                        )
                    if (
                        command["command"] == "waiting_chime"
                        and notification
                        and transcriber
                        and not interview.step
                        and command["id"] == transcriber.request_id
                        and transcriber.capture is not None
                        and not transcriber.capture.done
                    ):
                        notification.play(
                            {"id": command["id"], "reason": command["reason"]}
                        )
                if microphone is None or frames is None:
                    time.sleep(0.02)
                    continue
                samples = microphone.read()
                if samples is None:
                    continue
                if generation != microphone.generation:
                    frames.close()
                    frames = AudioFrames(
                        microphone.sample_rate,
                        clean_audio=args.denoise and not args.raw_audio,
                    )
                    detector.reset()
                    generation = microphone.generation
                    if model:
                        reset_model(model)
                for frame in frames.push(samples):
                    sequence += 1
                    muted = bool(voice and voice.muted)
                    if was_muted and not muted and model:
                        reset_model(model)
                    was_muted = muted
                    active_model = (
                        None
                        if muted
                        or interview_next
                        or interview.pending_result is not None
                        or (transcriber and transcriber.busy)
                        else model
                    )
                    level_db, score = predict_frame(active_model, frame)
                    emit("frame", level_db=level_db, score=score, sequence=sequence)
                    if speech_ready and transcriber is not None:
                        transcriber.feed(
                            sequence, frame.astype("<i2", copy=False).tobytes()
                        )
                    if model is not None and detector.update(score):
                        turn_id += 1
                        emit("turn_started", id=turn_id, trigger="wake")
                        if speech_ready and transcriber is not None:
                            activate_turn(turn_id)
                            if transcriber.start(turn_id, sequence):
                                reset_model(model)

        finally:
            if frames:
                frames.close()


def listen(args: WorkerOptions) -> None:
    """Run streaming or batch capture with the selected providers, devices and keyboard controls."""
    if audio_pipeline(args) == "legacy":
        return listen_legacy(args)
    from xupon.bootstrap.streaming_worker import listen_streaming

    listen_streaming(args)


def main() -> None:
    """Dispatch the command line using this module's listening pipeline."""
    from xupon.bootstrap.runtime import dispatch_installed

    dispatch_installed(listen)


if __name__ == "__main__":
    run_worker(main)
