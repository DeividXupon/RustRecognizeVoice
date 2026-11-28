"""Entry point for the exact local media command allowed in an isolated OpenCode session."""

import os
import sys
from pathlib import Path


def main() -> None:
    """Read the worker-owned job path and execute the configured local media action."""
    if len(sys.argv) != 5:
        raise SystemExit("Usage: job_runner.py INSTALL_ROOT UI_LANGUAGE SPEECH_LANGUAGE JOB_FILE")
    install, ui_language, speech_language, job = sys.argv[1:]
    package_root = Path(__file__).resolve().parents[4]
    sys.path.insert(0, str(package_root))
    resources = package_root if (package_root / "locales").is_dir() else package_root.parent
    os.environ.update(XUPON_ROOT=install, XUPON_CONFIG_DIR=str(Path(install) / "config"),
                      XUPON_RESOURCES=str(resources), XUPON_UI_LANGUAGE=ui_language,
                      XUPON_SPEECH_LANGUAGE=speech_language)
    import json

    from xupon.features.media_control.service import run_job
    print(json.dumps(run_job(job), ensure_ascii=False))


if __name__ == "__main__":
    main()
