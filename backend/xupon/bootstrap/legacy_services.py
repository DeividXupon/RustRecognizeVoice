"""Compose recognition, reply and playback services for the legacy worker."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from typing import TYPE_CHECKING

from xupon.adapters.weather.open_meteo.forecast import OpenMeteo
from xupon.bootstrap.cli import WorkerOptions
from xupon.bootstrap.cue_voice import playback_bank
from xupon.bootstrap.providers import Providers
from xupon.conversation.legacy_memory import LegacyConversationMemory
from xupon.conversation.ports import InputSource
from xupon.conversation.tools import Research
from xupon.features.people.registration import Interview
from xupon.features.people.sqlite_store import installed_people
from xupon.storage.database import current
from xupon.voice_interaction.events import EventPublisher, TurnFields, turn_fields

if TYPE_CHECKING:
    from xupon.conversation.legacy import AnswerWorker
    from xupon.features.calendar.service import CalendarService
    from xupon.features.people.identification import SpeakerWorker
    from xupon.voice_interaction.speech_input.ports import SpeechRecognizer
    from xupon.voice_interaction.speech_input.transcription import CommandTranscriber
    from xupon.voice_interaction.speech_output.legacy import VoiceWorker


def prepare_input(
    args: WorkerOptions,
    providers: Providers,
    lifecycle: ExitStack,
    emit: EventPublisher,
    publish_transcription: EventPublisher,
    publish_speaker: EventPublisher,
    audio_ready: Callable[[int, bytes], None],
) -> tuple[SpeechRecognizer, SpeakerWorker | None, CommandTranscriber]:
    """Start recognition and speaker identification with cleanup even on partial startup."""
    from xupon.features.people.identification import SpeakerWorker
    from xupon.voice_interaction.speech_input.observed import transcriber

    api = providers.recognizer(project=args.cloud_project, streaming=False, emit=emit)
    lifecycle.callback(api.close)
    identifier = providers.speaker_identifier()
    speakers = (
        SpeakerWorker(identifier, publish_speaker) if identifier is not None else None
    )
    if speakers:
        lifecycle.callback(speakers.close)
    capture = transcriber(api, publish_transcription, audio_ready=audio_ready)
    lifecycle.callback(capture.close)
    return api, speakers, capture


def publish_identification(
    states: dict[int, dict[str, object]],
    emit: EventPublisher,
    event: str,
    **raw_fields: object,
) -> None:
    """Bind identification updates to their original request before publishing them."""
    fields = turn_fields(raw_fields)
    state = states.setdefault(fields["id"], {})
    state.update(
        phase=fields.get("phase", "idle"), speaker_id=fields.get("speaker_id", "")
    )
    emit(event, **fields)


def prepare_replies(
    args: WorkerOptions,
    providers: Providers,
    context: LegacyConversationMemory,
    research: Research | None,
    publish: EventPublisher,
    calendar: CalendarService,
) -> tuple[AnswerWorker, Interview, str | None]:
    """Bind batch replies and private interviews to the same routing and memory owner."""
    from xupon.conversation.legacy import AnswerWorker

    api = providers.reply_generator(
        streaming=False,
        project=args.cloud_project,
        voice_enabled=not args.no_voice,
        research=research,
        weather=OpenMeteo(),
        calendar=calendar,
    )
    context.routed = getattr(api, "uses_intent_router", False) is True
    if context.routed:
        context.memory.on_expire = getattr(api, "reset_routing_context", None)
    interview = Interview(
        store=installed_people() if current() else None,
        project=args.cloud_project,
        structured=getattr(api, "structured_reply", None),
    )
    project = getattr(api, "project", None)
    return (
        AnswerWorker(api, publish),
        interview,
        project if isinstance(project, str) else None,
    )


def prepare_voice(
    args: WorkerOptions,
    providers: Providers,
    lifecycle: ExitStack,
    emit: EventPublisher,
) -> VoiceWorker:
    """Attach the selected batch voice and its local waiting audio to the legacy output."""
    from xupon.voice_interaction.speech_output.legacy import VoiceWorker

    synth = providers.synthesizer(streaming=False, lifecycle=lifecycle, emit=emit)
    return VoiceWorker(
        synth,
        emit,
        args.playback_backend,
        waiting_bank=playback_bank(synth, providers.settings),
    )


def publish_question(
    fields: TurnFields,
    original: str,
    context: LegacyConversationMemory | None,
    answers: AnswerWorker | None,
    emit: EventPublisher,
    speaker: dict[str, object] | None = None,
    *,
    source: InputSource = "stt",
) -> None:
    """Publish accepted input and give routing the original message and conversation history."""
    emit("transcription", **fields)
    if context:
        context.handoff(
            fields,
            original,
            answers,
            speaker or {"phase": "idle", "speaker_id": ""},
            source=source,
        )


def reset_context(
    context: LegacyConversationMemory,
    interview: Interview,
    transcriber: CommandTranscriber | None,
    request_id: int,
) -> None:
    """Retire local capture and verification before clearing the batch conversation."""
    if transcriber:
        transcriber.close()
        transcriber.input_lost()
    interview.reset()
    context.reset_context(request_id)
