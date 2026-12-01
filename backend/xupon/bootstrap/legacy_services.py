"""Compose recognition, reply and playback services for the legacy worker."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from typing import TYPE_CHECKING

from xupon.adapters.weather.open_meteo.forecast import OpenMeteo
from xupon.bootstrap.calendar import calendar_service
from xupon.bootstrap.cli import WorkerOptions
from xupon.bootstrap.providers import Providers, waiting_bank
from xupon.conversation.legacy_memory import LegacyConversationMemory
from xupon.conversation.tools import Research
from xupon.features.people.registration import Interview
from xupon.features.people.sqlite_store import installed_people
from xupon.storage.database import current
from xupon.voice_interaction.events import EventPublisher, TurnFields, turn_fields

if TYPE_CHECKING:
    from xupon.conversation.legacy import AnswerWorker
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
) -> tuple[AnswerWorker, Interview, str | None]:
    """Bind batch replies and private interviews to the same routing and memory owner."""
    from xupon.conversation.legacy import AnswerWorker

    api = providers.reply_generator(
        streaming=False,
        project=args.cloud_project,
        voice_enabled=not args.no_voice,
        research=research,
        weather=OpenMeteo(),
        calendar=calendar_service(),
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

    synth = providers.synthesizer(streaming=False, lifecycle=lifecycle)
    return VoiceWorker(
        synth, emit, args.playback_backend, waiting_bank=waiting_bank(synth)
    )


def publish_question(
    fields: TurnFields,
    context: LegacyConversationMemory | None,
    answers: AnswerWorker | None,
    speaker: dict[str, object] | None,
    emit: EventPublisher,
) -> None:
    """Publish accepted input and submit it with the active conversation history."""
    emit("transcription", **fields)
    if context:
        text = fields.get("text", "")
        history = context.begin(fields["id"], text)
        if answers and history is not None:
            answers.start(
                fields["id"],
                text,
                history=history,
                conversation_id=context.memory.session_id,
                turn_id=context.token,
                speaker=speaker or {"phase": "idle", "speaker_id": ""},
            )
