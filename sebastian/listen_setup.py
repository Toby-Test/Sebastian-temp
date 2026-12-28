"""Download the local speech-recognition model at install time."""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

from .voice_setup import Asset, fetch

MODEL = Asset(
    "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip",
    "vosk-model-small-en-us-0.15.zip",
    "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498",
)
MODEL_DIR = "vosk-model-small-en-us-0.15"


def install(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    target = root / MODEL_DIR
    if (target / "am").is_dir() or (target / "conf").is_dir():
        return target
    archive = fetch(MODEL, root)
    staging = root / "vosk.new"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    with zipfile.ZipFile(archive) as zipped:
        for info in zipped.infolist():
            target_path = (staging / info.filename).resolve()
            if not target_path.is_relative_to(staging.resolve()):
                raise RuntimeError("The speech model archive is unsafe")
            zipped.extract(info, staging)
    extracted = staging / MODEL_DIR
    if not extracted.is_dir():
        extracted = staging
    shutil.rmtree(target, ignore_errors=True)
    extracted.rename(target)
    shutil.rmtree(staging, ignore_errors=True)
    archive.unlink(missing_ok=True)
    return target
