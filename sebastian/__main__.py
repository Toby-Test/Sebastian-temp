"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import tarfile
import threading
import time
from pathlib import Path

from .app import Sebastian
from .config import Config, ConfigError
from .gateway import PINNED_MODEL, NearBackend, fetch_model_details, parse_model_details
from .listen_setup import install as install_listen
from .voice import FallbackVoice, VoiceError, build_voice, wav_seconds
from .voice_setup import install as install_voice
from .web import HOST, make_server


def serve(app: Sebastian) -> None:
    server = make_server(app)
    stop = threading.Event()
    app.briefer.start(stop)

    def shutdown(*_):
        stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    print(f"Sebastian is listening on http://{HOST}:{app.config.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()


def check_model(config: Config) -> int:
    """Verify the confidential model without sending a prompt."""
    try:
        price = parse_model_details(fetch_model_details())
        backend = NearBackend(config.api_key or None)
        try:
            backend.verify()
        finally:
            backend.close()
    except Exception as exc:  # noqa: BLE001
        print(f"Could not verify {PINNED_MODEL} ({type(exc).__name__}). "
              "Check the internet connection and the NEAR AI key.", file=sys.stderr)
        return 1
    print(f"Verified {PINNED_MODEL}.")
    print(f"Price per million tokens: US${price.input_nano / 1000:.2f} in, US${price.output_nano / 1000:.2f} out.")
    return 0


def voice_sample(config: Config, folder: Path) -> int:
    """Write a sample from each engine and report its speed."""
    engine = build_voice(config)
    if engine is None:
        print("Voice is switched off.", file=sys.stderr)
        return 1
    engines = [engine.primary, engine.backup] if isinstance(engine, FallbackVoice) else [engine]
    folder.mkdir(parents=True, exist_ok=True)
    worked = 0
    for each in engines:
        if hasattr(each, "min_speed"):
            each.min_speed = 0.0
        started = time.monotonic()
        try:
            audio = each.speak("Good day. I am Sebastian, at your service.")
        except VoiceError as exc:
            print(f"{each.name}: {exc}", file=sys.stderr)
            continue
        speed = wav_seconds(audio) / (time.monotonic() - started)
        target = folder / f"{each.name.lower().replace(' ', '-')}.wav"
        target.write_bytes(audio)
        print(f"{each.name}: {speed:.1f}x real time, saved to {target}")
        worked += 1
    return 0 if worked else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sebastian", description="Sebastian, a private butler")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the web page and the morning brief")
    sub.add_parser("brief", help="prepare and print today's brief")
    sub.add_parser("check", help="verify the confidential model without sending a prompt")
    setup = sub.add_parser("voice-setup", help="download the voice models")
    setup.add_argument("--phonon-only", action="store_true")
    sub.add_parser("listen-setup", help="download the speech-recognition model")
    load = sub.add_parser("coach-load", help="load a coach profile from a JSON file outside the checkout")
    load.add_argument("profile")
    sample = sub.add_parser("voice-sample", help="write a sample of each voice")
    sample.add_argument("folder")
    ask = sub.add_parser("ask", help="send one message and print the reply")
    ask.add_argument("text", nargs="+")
    args = parser.parse_args(argv)

    try:
        config = Config.from_env()
        if args.command == "check":
            return check_model(config)
        if args.command == "voice-setup":
            try:
                install_voice(config.voice_dir, zonos=not args.phonon_only)
            except (OSError, RuntimeError, tarfile.TarError) as exc:
                print(f"Could not download the voice files: {exc}", file=sys.stderr)
                return 1
            return 0
        if args.command == "coach-load":
            app = Sebastian(config)
            try:
                profile = app.coach.load_profile_file(Path(args.profile))
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                print(f"Could not load the coach profile: {exc}", file=sys.stderr)
                return 1
            finally:
                app.close()
            print(
                f"Coach profile saved locally: {profile.get('weight_kg')} kg, "
                f"{profile.get('height_cm')} cm, phase {profile.get('phase')}."
            )
            return 0
        if args.command == "listen-setup":
            try:
                install_listen(config.listen_dir.parent)
            except (OSError, RuntimeError) as exc:
                print(f"Could not download the speech-recognition files: {exc}", file=sys.stderr)
                return 1
            return 0
        if args.command == "voice-sample":
            return voice_sample(config, Path(args.folder))
        app = Sebastian(config)
    except (ConfigError, ValueError) as exc:
        print(f"Sebastian could not start: {exc}", file=sys.stderr)
        return 2
    try:
        if args.command == "brief":
            print(app.briefer.prepare()["text"])
        elif args.command == "ask":
            print(app.butler.converse(" ".join(args.text)))
        else:
            serve(app)
    finally:
        app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
