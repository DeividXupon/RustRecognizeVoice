"""Store browser uploads and apply wake-word selections through settings revisions."""

import hashlib
from collections.abc import Callable, Mapping
from pathlib import Path

from xupon.features.dashboard.files import replace_files
from xupon.features.dashboard.settings import InputError
from xupon.storage import configuration
from xupon.storage.database import Database
from xupon.voice_interaction.wake_word import models


Inspect = Callable[[Path], Mapping[str, object]]


def view(root: Path, values: dict[str, object], inspect: Inspect) -> dict[str, object]:
    """Report the selection, labels and thresholds without exposing filesystem paths."""
    entries = models.catalog(root, values)
    return {
        "active_id": models.active_id(values, entries),
        "models": [
            {
                "id": ident,
                "name": model.name,
                "threshold": model.threshold,
                "metrics": inspect(model.path),
            }
            for ident, model in entries.items()
        ],
    }


def read(database: Database, inspect: Inspect) -> dict[str, object]:
    """Return the saved wake-word library from one SQLite snapshot."""
    with database.connect(readonly=True) as conn:
        values = configuration.read_profile(conn, database, "wake")
    return view(database.root, values, inspect)


def select(
    database: Database, body: dict[str, object], inspect: Inspect
) -> dict[str, object]:
    """Schedule a worker restart only when selecting a different available model."""
    ident = body.get("id")
    with database.transaction() as conn:
        values = configuration.read_profile(conn, database, "wake")
        entries = models.catalog(database.root, values)
        if (
            not isinstance(ident, str)
            or ident not in entries
            or not entries[ident].path.is_file()
        ):
            raise InputError("wake_model_missing")
        revision = None
        if ident != models.active_id(values, entries):
            fields = configuration.update(
                conn, database, {"wake": {"wake_model_id": ident}}
            )
            revision = configuration.audit(conn, fields, "dashboard")
            values["wake_model_id"] = ident
    return {**view(database.root, values, inspect), "revision": revision}


def edit_threshold(
    database: Database, body: dict[str, object], inspect: Inspect
) -> dict[str, object]:
    """Save a model's score threshold and restart only when its active value changes."""
    raw = body.get("threshold")
    try:
        threshold = float(raw) if isinstance(raw, str) else 0.0
    except ValueError:
        raise InputError("wake_invalid_threshold") from None
    if not 0 < threshold <= 1:
        raise InputError("wake_invalid_threshold")
    ident = body.get("id")
    revision = None
    with database.transaction() as conn:
        values = configuration.read_profile(conn, database, "wake")
        entries = models.catalog(database.root, values)
        if not isinstance(ident, str) or ident not in entries:
            raise InputError("wake_model_missing")
        if threshold != entries[ident].threshold:
            saved = {**models.thresholds(values), ident: threshold}
            fields = configuration.update(
                conn, database, {"wake": {"wake_thresholds": saved}}
            )
            values["wake_thresholds"] = saved
            if ident == models.active_id(values, entries):
                revision = configuration.audit(conn, fields, "dashboard")
    return {**view(database.root, values, inspect), "revision": revision}


def upload(
    database: Database,
    source: Path,
    name: str,
    filename: str,
    validate: Callable[[Path], bool],
    inspect: Inspect,
) -> dict[str, object]:
    """Validate a single staged ONNX file, then store its bytes before publishing its metadata."""
    name = name.strip()
    if not name or len(name) > 80 or not name.isprintable():
        raise InputError("wake_invalid_name")
    if (
        Path(filename).suffix.lower() != ".onnx"
        or not 0 < source.stat().st_size <= models.MAX_UPLOAD_BYTES
    ):
        raise InputError("wake_invalid_model")
    data = source.read_bytes()
    ident = hashlib.sha256(data).hexdigest()
    target = models.classifier_path(database.root, ident)
    if not validate(source):
        raise InputError("wake_invalid_model")
    with database.transaction() as conn:
        values = configuration.read_profile(conn, database, "wake")
        names = models.custom_names(values)
        if ident not in names or not target.is_file():
            replace_files({target: data})
        if ident not in names:
            names[ident] = name
            configuration.update(conn, database, {"wake": {"models": names}})
            values["models"] = names
    return {**view(database.root, values, inspect), "id": ident}
