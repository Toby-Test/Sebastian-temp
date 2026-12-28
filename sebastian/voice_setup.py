"""Download the voice models and runtime at install time."""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import tarfile
from dataclasses import dataclass
from pathlib import Path
from urllib import request as http

LLAMA_BUILD = "b13368"
LLAMA = {
    "x86_64": ("x64", "20bc773e5520fd593df1cd7f51d9845f4b7e565296fbda940db739727358ba83"),
    "aarch64": ("arm64", "d8d87879ea308f4f3e6bfcd2ed2b913e39da20d1da890958607be6aa51494580"),
}

HF = "https://huggingface.co"
ZONOS = f"{HF}/ggml-org/ZONOS3-Mini-GGUF/resolve/932e429e3c75b5eda8325bf9c21f6c3d2b3059e2"
PHONON = f"{HF}/gradium/phonon-31m-en/resolve/92741c5b07d085ff840e26fea8ce43110b87852f"
PHONON_VOICES = f"{HF}/gradium/phonon-voices/resolve/48cc4f312168a83651a71485b58640f09ad4bc36"


@dataclass(frozen=True)
class Asset:
    url: str
    path: str
    sha256: str


ZONOS_ASSETS = (
    Asset(f"{ZONOS}/ZONOS3-Mini-Q8_0.gguf", "zonos3/ZONOS3-Mini-Q8_0.gguf",
          "60568efc88e2f9231f4f5c061e246421f575986642d72ab9ae68f77d6cf76be4"),
    Asset(f"{ZONOS}/mmproj-ZONOS3-Mini-F32.gguf", "zonos3/mmproj-ZONOS3-Mini-F32.gguf",
          "aeeb92325b4b6927bef656390b78e1246148065f947d8b59c2663557a809414d"),
)

PHONON_ASSETS = (
    Asset(f"{PHONON}/config.json", "phonon/config.json",
          "b5d0f88353638370d94035b7d73d7d6577c0554d78f8d7ecfd40490aae39ae85"),
    Asset(f"{PHONON}/tokenizer.json", "phonon/tokenizer.json",
          "691a00068fa7b989f2f3e5ae5daa2d1a5bb319f2d5360deafcfb19a8bb6e7936"),
    Asset(f"{PHONON}/model.q8.gguf", "phonon/model.q8.gguf",
          "a7d9aad2cd6dc66473f24a08bc6d2939030ef4d751ef82349361fbef3272dbae"),
    Asset(f"{PHONON_VOICES}/voices/YyKcxPG7iIgS3jsK.safetensors", "phonon/voices/Hugh.safetensors",
          "3169d74b47a54d1eb15e4c243f56393abe9fe90c7e1c308ecf96ee67618b152a"),
)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def fetch(asset: Asset, root: Path) -> Path:
    target = root / asset.path
    if target.is_file() and sha256_of(target) == asset.sha256:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    print(f"  Downloading {target.name}", flush=True)
    req = http.Request(asset.url, headers={"User-Agent": "sebastian-installer"})
    digest = hashlib.sha256()
    try:
        with http.urlopen(req, timeout=60) as response, partial.open("wb") as out:  # noqa: S310
            while block := response.read(1 << 20):
                digest.update(block)
                out.write(block)
        if digest.hexdigest() != asset.sha256:
            raise RuntimeError(f"{target.name} did not match its checksum")
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target


def install_llama(root: Path) -> Path:
    home = root / "llama"
    marker = home / f".{LLAMA_BUILD}"
    if marker.exists() and (home / "llama-server").is_file():
        return home / "llama-server"
    machine = platform.machine()
    if machine not in LLAMA:
        raise RuntimeError(f"No llama.cpp build for {machine}")
    arch, digest = LLAMA[machine]
    name = f"llama-{LLAMA_BUILD}-bin-ubuntu-{arch}.tar.gz"
    archive = fetch(Asset(f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_BUILD}/{name}",
                          name, digest), root)
    staging = root / "llama.new"
    shutil.rmtree(staging, ignore_errors=True)
    with tarfile.open(archive) as tar:
        tar.extractall(staging, filter="data")
    shutil.rmtree(home, ignore_errors=True)
    (staging / f"llama-{LLAMA_BUILD}").rename(home)
    shutil.rmtree(staging, ignore_errors=True)
    archive.unlink()
    marker.touch()
    return home / "llama-server"


def install(root: Path, zonos: bool = True) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for asset in PHONON_ASSETS:
        fetch(asset, root)
    if zonos:
        install_llama(root)
        for asset in ZONOS_ASSETS:
            fetch(asset, root)
