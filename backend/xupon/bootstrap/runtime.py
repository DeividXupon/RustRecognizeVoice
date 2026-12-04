"""Compose installation-local persistence for a listening worker."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

from xupon.bootstrap.cli import WorkerOptions, audio_pipeline, dispatch
from xupon.bootstrap.protocol import emit
from xupon.bootstrap.regional import regional
from xupon.storage import activity, telemetry
from xupon.storage.configuration import pin, profile, unpin
from xupon.storage.database import Database, activate
from xupon.storage.lifecycle import (
    attach_revision,
    begin_run,
    collect_expired,
    installation_lock,
    notify,
)
from xupon.storage.migration import initialize
from xupon.voice_interaction.wake_word import models


@contextmanager
def listening_storage(args: WorkerOptions) -> Iterator[None]:
    """Bind a new worker to its own run, settings revision and diagnostics queue."""
    database = Database(Path.cwd())
    external_id = os.environ.get("XUPON_WORKER_RUN_ID")
    run_id = external_id or uuid4().hex
    mode = audio_pipeline(args)
    with ExitStack() as resources:
        if not external_id:
            resources.enter_context(installation_lock(database))
            initialize(database)
            collect_expired(database)
            begin_run(database, run_id, run_id, "python", mode)
        activate(database)
        regional.cache_clear()
        attach_revision(database, run_id, pin(database))
        if args.managed_wake_model and not args.text_only:
            settings = profile("wake") or {}
            catalog = models.catalog(database.root, settings)
            classifier = catalog[models.active_id(settings, catalog)]
            args.model = classifier.path
            args.wake_extractors = database.root / "models"
            if not args.wake_threshold_override:
                args.threshold = classifier.threshold
            if args.word is None:
                emit("wake_model", word=classifier.name)
        runtime = telemetry.Runtime(database, run_id)
        observer = activity.Activity(
            runtime, mode, not args.no_answer, not args.no_voice, args.model.name
        )
        telemetry.activate(runtime)
        activity.activate(observer)
        failed = False
        try:
            yield
        except Exception as error:
            name = type(error).__name__
            telemetry.log(
                "worker",
                "error",
                "worker_exception",
                f"Voice process failed with {name}.",
            )
            failed = True
            raise
        finally:
            observer.close()
            runtime.close()
            activity.activate(None)
            telemetry.activate(None)
            if not external_id:
                notify(database, run_id, "failed" if failed else "stopped")
            unpin()
            activate(None)
            regional.cache_clear()


def dispatch_installed(listen: Callable[[WorkerOptions], None]) -> None:
    """Select storage before listening while device listing remains a lightweight command."""

    def installed(args: WorkerOptions) -> None:
        """Bind persistence for the selected listening pipeline."""
        with listening_storage(args):
            listen(args)

    dispatch(installed)
