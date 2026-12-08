"""Compile and upload firmware/shamwari_uno to the Uno, then confirm it talks.

    python -m nodebridge.flash [--port COM6] [--compile-only]

Uses arduino-cli: on PATH, or the copy bundled with the Arduino IDE 2. Installs the
AVR core and the two DHT libraries if they are missing (needs internet once).
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKETCH = ROOT / "firmware" / "shamwari_uno"
FQBN = "arduino:avr:uno"
LIBRARIES = ["DHT sensor library", "Adafruit Unified Sensor"]


class FlashError(RuntimeError):
    def __init__(self, message: str, hints: list[str] | tuple = ()):
        super().__init__(message)
        self.hints = list(hints)


def find_cli() -> str | None:
    found = shutil.which("arduino-cli")
    if found:
        return found
    bundled = Path("resources") / "app" / "lib" / "backend" / "resources" / "arduino-cli.exe"
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        if base:
            candidate = Path(base) / "Arduino IDE" / bundled
            if candidate.exists():
                return str(candidate)
    return None


def _run(cli: str, args: list[str], log, timeout: int = 600) -> subprocess.CompletedProcess:
    r = subprocess.run([cli, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout)
    if log:
        log(f"$ arduino-cli {' '.join(args)}\n{r.stdout}{r.stderr}")
    return r


def ensure_toolchain(cli: str, log=None) -> None:
    cores = _run(cli, ["core", "list"], log).stdout
    if "arduino:avr" not in cores:
        r = _run(cli, ["core", "install", "arduino:avr"], log, timeout=1800)
        if r.returncode != 0:
            raise FlashError("Installing the Arduino AVR core failed.", ["It downloads once; check the internet connection."])
    libs = _run(cli, ["lib", "list"], log).stdout
    for lib in LIBRARIES:
        if lib.lower() not in libs.lower():
            r = _run(cli, ["lib", "install", lib], log, timeout=900)
            if r.returncode != 0:
                raise FlashError(f"Installing the Arduino library '{lib}' failed.",
                                 ["Install it from the Arduino IDE's Library Manager, then try again."])


def compile_sketch(cli: str, log=None) -> str:
    r = _run(cli, ["compile", "--fqbn", FQBN, str(SKETCH)], log)
    if r.returncode != 0:
        raise FlashError("The firmware did not compile.", [line for line in r.stderr.splitlines() if "error" in line][:5])
    size = next((line for line in r.stdout.splitlines() if line.startswith("Sketch uses")), "")
    return size


DIAG_FLAGS = ["--build-property", "compiler.cpp.extra_flags=-DSHAMWARI_DIAG"]


def upload(cli: str, port: str, log=None, diag: bool = False) -> None:
    """Upload the normal build, or compile-and-upload the bench diagnostic build."""
    args = (["compile", "--fqbn", FQBN, *DIAG_FLAGS, "--upload", "-p", port, str(SKETCH)] if diag
            else ["upload", "-p", port, "--fqbn", FQBN, str(SKETCH)])
    r = _run(cli, args, log)
    if r.returncode != 0:
        detail = (r.stderr or r.stdout).strip().splitlines()[-3:]
        raise FlashError(f"Uploading to {port} failed.", [
            "Close the Arduino IDE's Serial Monitor (it holds the port), then try again.",
            "Check the USB cable and that the board is an Uno.", *detail])


def wait_for_firmware(port: str, seconds: float = 8.0) -> str | None:
    """Open the port (which resets the Uno) and wait for the boot message."""
    import serial

    from .protocol import Boot, ProtocolError, parse_line

    deadline = time.monotonic() + seconds
    saw_reading = False
    with serial.Serial(port, 115200, timeout=0.3) as s:
        s.reset_input_buffer()
        while time.monotonic() < deadline:
            line = s.readline().decode("ascii", errors="replace")
            try:
                msg = parse_line(line)
            except ProtocolError:
                continue
            if isinstance(msg, Boot):
                return msg.firmware
            saw_reading = saw_reading or msg is not None  # may be a stale replay; keep waiting for boot
    return "running (no boot message seen)" if saw_reading else None


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m nodebridge.flash", description=__doc__.split("\n\n")[0])
    p.add_argument("--port", help="default: the Arduino found on USB (COM6 on the bench)")
    p.add_argument("--compile-only", action="store_true")
    p.add_argument("--diag", action="store_true",
                   help="upload the bench diagnostic build (forced no-echo samples, scaled distance)")
    args = p.parse_args(argv)
    cli = find_cli()
    if not cli:
        print("arduino-cli not found: install the Arduino IDE 2 or arduino-cli.", file=sys.stderr)
        return 2
    try:
        ensure_toolchain(cli)
        print(f"compiled: {compile_sketch(cli)}")
        if args.compile_only:
            if args.diag:
                r = _run(cli, ["compile", "--fqbn", FQBN, *DIAG_FLAGS, str(SKETCH)], None)
                print("diagnostic build:", "ok" if r.returncode == 0 else r.stderr[-400:])
                return r.returncode
            return 0
        from .ports import find_uno_ports

        port = args.port or (find_uno_ports() or [None])[0]
        if not port:
            raise FlashError("No Arduino found on USB.", ["Plug the Uno in, or pass --port COM6."])
        upload(cli, port, print, diag=args.diag)
        fw = wait_for_firmware(port)
        if not fw:
            raise FlashError(f"Uploaded, but the board on {port} did not answer.", ["Press the Uno's reset button."])
        print(f"{port}: {fw}")
        return 0
    except FlashError as exc:
        print(f"failed: {exc}", file=sys.stderr)
        for h in exc.hints:
            print(f"  {h}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
