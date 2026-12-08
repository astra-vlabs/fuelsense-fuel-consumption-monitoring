"""One-click launcher behind start.bat.

First run: installs the pinned packages into .venv, then provisions the configuration,
database, admin account and simulator device, then starts the system. Later runs
verify that setup is intact (quickly, repairing anything missing) and start the system.

    start.bat                 server + the Uno on USB (or an emulated Uno) + browser
    start.bat --flash         upload firmware/shamwari_uno to the Uno first
    start.bat --serial COM6   use this port for the Uno (otherwise a list of ports is shown)
    start.bat --no-prompt     take the default port without asking
    start.bat --no-uno        ignore any Uno on USB
    start.bat --no-sim        no stand-in node when no Uno is found (ESP32 nodes only)
    start.bat --port 5050     another port (the ESP32's secrets.h must match)
    start.bat --local-only    listen on this computer only (no firewall prompt)
    start.bat --no-browser    do not open the dashboard
    start.bat --setup-only    set up or verify, then exit
    start.bat --repair        reinstall the packages and re-check every setup step
    start.bat --reset-admin   issue a new admin password

Only the standard library is imported at module level: this file must run before the
packages exist.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTANCE = ROOT / "instance"
LOGS = INSTANCE / "logs"
SETUP_MARKER = INSTANCE / "setup-complete.json"
REQUIREMENTS = ROOT / "requirements.txt"
PY_MIN, PY_MAX = (3, 11), (3, 13)  # scikit-learn 1.8 needs 3.11+; numpy 2.2.6 has no 3.14 wheels
DEFAULT_PORT = 5000
IMPORTS = ["flask", "werkzeug", "sklearn", "numpy", "scipy", "joblib", "waitress"]
IS_WINDOWS = os.name == "nt"
LOG_MAX_BYTES = 5 * 1024 * 1024


class LaunchError(Exception):
    def __init__(self, message: str, hints: list[str] | tuple = ()):
        super().__init__(message)
        self.hints = list(hints)


# ---------------------------------------------------------------- console output
class Out:
    COLORS = {"OK": "32", "DONE": "32", "....": "36", "WARN": "33", "FAIL": "31", "INFO": "0"}

    def __init__(self):
        self.color = not os.environ.get("NO_COLOR") and sys.stdout.isatty() and self._enable_vt()

    @staticmethod
    def _enable_vt() -> bool:
        if not IS_WINDOWS:
            return True
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                return False
            return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
        except Exception:
            return False

    def tag(self, tag: str, message: str, *details: str) -> None:
        label = f"[{tag:^4}]"
        if self.color:
            label = f"\033[{self.COLORS.get(tag, '0')}m{label}\033[0m"
        print(f"  {label} {message}", flush=True)
        for d in details:
            print(f"         {d}", flush=True)

    def heading(self, text: str) -> None:
        print(f"\n  {text}\n  {'-' * len(text)}", flush=True)


out = Out()


# ---------------------------------------------------------------- logs
def open_log(name: str):
    LOGS.mkdir(parents=True, exist_ok=True)
    path = LOGS / f"{name}.log"
    if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
        path.replace(path.with_suffix(".log.1"))
    fh = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    fh.write(f"\n===== {datetime.now().isoformat(timespec='seconds')} =====\n")
    return fh


def tail(path: Path, lines: int = 15) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
    except OSError:
        return []


# ---------------------------------------------------------------- 1. python
def check_python() -> None:
    v = sys.version_info[:2]
    if not (PY_MIN <= v <= PY_MAX):
        raise LaunchError(
            f"Python {v[0]}.{v[1]} is not supported; Shamwari needs Python 3.11, 3.12 or 3.13.",
            ["Install Python 3.13 from https://www.python.org/downloads/,",
             "delete the .venv folder in the project, then run start.bat again."])
    if sys.prefix == sys.base_prefix:
        raise LaunchError("The launcher must run inside the project's virtual environment.",
                          ["Start the system with start.bat; it creates and uses .venv."])
    out.tag("OK", f"Python {platform.python_version()} (virtual environment .venv)")


# ---------------------------------------------------------------- 2. packages
def _requirements_digest() -> str:
    return hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()


def _marker() -> Path:
    return Path(sys.prefix) / "fuelsense-requirements.sha256"


def _imports_ok() -> bool:
    r = subprocess.run([sys.executable, "-c", "import " + ", ".join(IMPORTS)], capture_output=True)
    return r.returncode == 0


def _pins_satisfied() -> bool:
    """Every ``name==version`` in requirements.txt is installed at exactly that version
    (the frozen model is a pickle, so scikit-learn drifting would be a real problem)."""
    from importlib import metadata

    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if "==" not in line:
            continue
        name, version = (x.strip() for x in line.split("==", 1))
        try:
            if metadata.version(name) != version:
                return False
        except metadata.PackageNotFoundError:
            return False
    return True


def ensure_packages(force: bool) -> None:
    if not REQUIREMENTS.exists():
        raise LaunchError("requirements.txt is missing from the project folder.")
    digest = _requirements_digest()
    marker = _marker()
    if (not force and marker.exists() and marker.read_text().strip() == digest
            and _pins_satisfied() and _imports_ok()):
        out.tag("OK", "Python packages installed")
        return

    log = open_log("setup")
    if subprocess.run([sys.executable, "-m", "pip", "--version"], capture_output=True).returncode != 0:
        out.tag("....", "pip is missing from .venv; installing it")
        r = subprocess.run([sys.executable, "-m", "ensurepip", "--upgrade"], capture_output=True, text=True)
        log.write(r.stdout + r.stderr)
        if r.returncode != 0:
            raise LaunchError("pip could not be installed into .venv.",
                              ["Delete the .venv folder and run start.bat again.",
                               f"Details: {LOGS / 'setup.log'}"])

    out.tag("....", "Installing Python packages (first run downloads about 100 MB; a few minutes)")
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
           "--progress-bar", "off", "--retries", "5", "--timeout", "60", "-r", str(REQUIREMENTS)]
    if force:
        cmd.insert(4, "--force-reinstall")
    log.write("$ " + " ".join(cmd) + "\n")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", cwd=ROOT)
    shown = ("Collecting", "Successfully installed", "ERROR")
    for line in proc.stdout:
        log.write(line)
        if line.startswith(shown):
            print(f"         {line.rstrip()[:110]}", flush=True)
    rc = proc.wait()
    log.close()
    if rc != 0 or not _imports_ok():
        raise LaunchError("Installing the Python packages failed.", [
            "The first run needs an internet connection (pip downloads from pypi.org).",
            "Behind a proxy? Set HTTPS_PROXY=http://host:port before running start.bat.",
            f"Full pip output: {LOGS / 'setup.log'}",
            "Then run start.bat again; finished downloads are reused."])
    marker.write_text(digest)
    out.tag("DONE", "Python packages installed")


# ---------------------------------------------------------------- 3. provisioning
def provision(args) -> dict:
    sys.path.insert(0, str(ROOT))
    from app.provision import (ProvisionError, ensure_admin, ensure_config, ensure_database, ensure_mail_config,
                               ensure_uno_devices)

    INSTANCE.mkdir(parents=True, exist_ok=True)
    first = not SETUP_MARKER.exists()
    previous = {}
    if not first:
        try:
            previous = json.loads(SETUP_MARKER.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = {}
        since = str(previous.get("completed_at") or "")[:10]
        out.tag("OK", f"Setup already complete{f' (since {since})' if since else ''}; checking it is intact")

    def show(result):
        if first or result.status != "ok":
            out.tag("DONE" if result.status == "done" else "OK", result.message)

    try:
        show(ensure_config(ROOT))
        from app import create_app

        db_path = INSTANCE / "fuelsense.sqlite3"
        existed = db_path.exists()
        app = create_app()
        show(ensure_database(app, existed))
        admin_result, admin = ensure_admin(app, INSTANCE, reset=args.reset_admin)
        show(admin_result)
        for result in ensure_uno_devices(app, INSTANCE):
            show(result)
        show(ensure_mail_config(INSTANCE))
        from fuelsense.settings import ConfigStore

        cfg, cal = ConfigStore(ROOT / "config").active()
    except ProvisionError as exc:
        raise LaunchError(str(exc), exc.hints) from exc

    now = datetime.now().isoformat(timespec="seconds")
    SETUP_MARKER.write_text(json.dumps({
        "completed_at": previous.get("completed_at") or now,
        "last_checked_at": now,
        "python": platform.python_version(),
        "config": cfg,
        "calibration": cal,
    }, indent=2), encoding="utf-8")
    if first:
        out.tag("DONE", "Setup complete; later runs skip straight to starting the system")
    return {"admin": admin, "config": cfg, "calibration": cal}


# ---------------------------------------------------------------- 4. processes
class _KillOnCloseJob:
    """A Windows job object that ends every process in it when the launcher exits,
    including when its window is closed or it is killed (no orphans holding the port).

    Children are added explicitly, not inherited: the venv redirector that started the
    launcher runs it inside a job with silent breakaway, so anything the launcher spawns
    would otherwise slip out. Each child is created suspended, added, then resumed, so
    the redirector inside it cannot start the real interpreter before it is contained.
    """

    def __init__(self):
        self.handle = None
        if not IS_WINDOWS:
            return
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll")

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        # declared signatures: handles are pointer-sized and must not be squeezed into a C int
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        ntdll.NtResumeProcess.restype = ctypes.c_long
        ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
        self.k32, self.ntdll = k32, ntdll

        job = k32.CreateJobObjectW(None, None)
        info = EXTENDED()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if job and k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            self.handle = job

    @property
    def creationflags(self) -> int:
        return 0x00000004 if self.handle else 0  # CREATE_SUSPENDED

    def adopt(self, proc: subprocess.Popen) -> bool:
        """Add a just-created (suspended) process to the job, then let it run."""
        if not self.handle:
            return False
        handle = int(proc._handle)
        ok = bool(self.k32.AssignProcessToJobObject(self.handle, handle))
        self.ntdll.NtResumeProcess(handle)  # always resume, contained or not
        return ok


class Child:
    def __init__(self, name: str, args: list[str]):
        self.name = name
        self.args = args
        self.log_path = LOGS / f"{name}.log"
        self.proc: subprocess.Popen | None = None
        self.log = None
        self.restarts: list[float] = []

    def start(self, job: _KillOnCloseJob) -> None:
        self.log = open_log(self.name)
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if IS_WINDOWS else 0  # Ctrl+C is handled here
        self.proc = subprocess.Popen(self.args, cwd=ROOT, stdout=self.log, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, env=env,
                                     creationflags=flags | job.creationflags)
        if job.handle and not job.adopt(self.proc):
            out.tag("WARN", f"Could not tie the {self.name} to this window.",
                    "If you close the window instead of pressing Q, end python.exe in Task Manager.")

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self) -> None:
        if self.proc is None:
            return
        if self.proc.poll() is None:
            if IS_WINDOWS:
                # .venv\Scripts\python.exe is a redirector with the real interpreter as its
                # child, so the whole tree must go.
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True)
            else:
                self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.log:
            self.log.close()
            self.log = None


def _listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _bindable(host: str, port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if IS_WINDOWS:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _instance_id() -> str:
    # same formula as app.instance_id(); duplicated so this works before packages exist
    return hashlib.sha256(str(ROOT.resolve()).lower().encode()).hexdigest()[:16]


def _shamwari_at(port: int) -> str | None:
    """'ours' if this project's server answers on the port, 'other' if another Shamwari
    copy does (e.g. a second folder of the project), None otherwise."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as res:
            data = json.loads(res.read(4000))
            if data.get("app") == "shamwari":
                return "ours" if data.get("instance") == _instance_id() else "other"
    except Exception:
        pass
    try:  # older copies have no /healthz
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/login", timeout=3) as res:
            return "other" if res.status == 200 and b"Shamwari" in res.read(20000) else None
    except Exception:
        return None


def _is_shamwari(port: int) -> bool:
    return _shamwari_at(port) == "ours"


def _lan_ip() -> str | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; picks the outward interface
        ip = s.getsockname()[0]
        return None if ip.startswith("127.") else ip
    except OSError:
        return None
    finally:
        s.close()


def choose_port(args) -> tuple[int, bool]:
    """(port, already_running)."""
    port = args.port or DEFAULT_PORT
    owner = _shamwari_at(port) if _listening(port) else None
    if owner == "ours":
        return port, True
    if _bindable(args.host, port) and not _listening(port):
        return port, False
    what = "another copy of Shamwari (a different project folder)" if owner == "other" else "another program"
    if args.port:
        raise LaunchError(f"Port {port} is already in use by {what}.",
                          [f"Stop it, or pick another port: start.bat --port {port + 50}"])
    for candidate in range(DEFAULT_PORT + 1, DEFAULT_PORT + 50):
        if _listening(candidate) and _shamwari_at(candidate) == "ours":
            return candidate, True
        if _bindable(args.host, candidate) and not _listening(candidate):
            out.tag("WARN", f"Port {DEFAULT_PORT} is used by {what}; using {candidate} instead.",
                    f"An ESP32 node must then use port {candidate} in its secrets.h (SERVER_URL).")
            return candidate, False
    raise LaunchError(f"No free port between {DEFAULT_PORT} and {DEFAULT_PORT + 49}.",
                      ["Close some programs, or choose a port: start.bat --port 8080"])


def wait_for_server(server: Child, port: int, timeout_s: float = 60) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not server.running():
            raise LaunchError("The server stopped while starting.",
                              [f"Last lines of {server.log_path}:", *tail(server.log_path)])
        if _is_shamwari(port):
            return
        time.sleep(0.5)
    raise LaunchError(f"The server did not answer within {int(timeout_s)} seconds.",
                      [f"Last lines of {server.log_path}:", *tail(server.log_path)])


def _key_pressed() -> str | None:
    if not IS_WINDOWS:
        return None
    try:
        import msvcrt

        if msvcrt.kbhit():
            return msvcrt.getwch()
    except Exception:
        pass
    return None


NODE_CHOICE = INSTANCE / "node_port.json"  # the port picked last time
EMULATE, NO_NODE, RESCAN = "emulate", "none", "rescan"


def _remembered() -> str | None:
    try:
        return json.loads(NODE_CHOICE.read_text(encoding="utf-8")).get("selection")
    except (OSError, ValueError, AttributeError):
        return None


def _remember(selection: str) -> None:
    try:
        NODE_CHOICE.write_text(json.dumps({"selection": selection}) + "\n", encoding="utf-8")
    except OSError:
        pass


def default_selection(ports, remembered: str | None, no_sim: bool = False) -> str:
    """Last time's port if it is still plugged in, else the first Arduino-compatible port,
    else last time's emulated/none choice, else the emulated Uno."""
    devices = {p.device.upper(): p.device for p in ports}
    if remembered and remembered.upper() in devices:
        return devices[remembered.upper()]
    arduino = [p.device for p in ports if p.arduino_like]
    if arduino:
        return arduino[0]
    if remembered in (EMULATE, NO_NODE):
        return remembered
    return NO_NODE if no_sim else EMULATE


def parse_choice(text: str, ports, default: str) -> str | None:
    """A selection for what was typed (number, port name, E, N, R), the default for an
    empty answer, or None if it means nothing."""
    t = text.strip()
    if not t:
        return default
    if t.isdigit():
        i = int(t)
        return ports[i - 1].device if 1 <= i <= len(ports) else None
    low = t.lower()
    if low in ("e", "emulate", "emulated"):
        return EMULATE
    if low in ("n", "none"):
        return NO_NODE
    if low in ("r", "rescan", "refresh"):
        return RESCAN
    if low.startswith("com") and low[3:].isdigit():  # a port that is not listed (yet)
        return "COM" + low[3:]
    return None


def _label(selection: str, ports) -> str:
    if selection == EMULATE:
        return "E (emulated Uno)"
    if selection == NO_NODE:
        return "N (no sensor node)"
    for i, p in enumerate(ports, 1):
        if p.device == selection:
            return f"{i} ({p.device})"
    return selection


def print_ports(ports, remembered: str | None) -> None:
    out.heading("Sensor node: serial ports")
    if not ports:
        print("    (no serial ports found; plug the Uno in and press R to rescan)")
    for i, p in enumerate(ports, 1):
        notes = []
        if p.arduino_like:
            notes.append(f"Arduino-compatible ({p.chip})")
        if remembered and p.device.upper() == remembered.upper():
            notes.append("used last time")
        print(f"    {i:>2}  {p.device:<7} {p.description[:44]:<44} {', '.join(notes)}")
    print(f"     E  Emulated Uno (no hardware){'':<17} {'used last time' if remembered == EMULATE else ''}")
    print("     N  No sensor node (server only; ESP32 nodes can still post)")
    print("     R  Rescan the ports")
    print(flush=True)


def _console_answer(prompt_for, timeout_s: float) -> str | None:
    """Read a line, showing a countdown until the first key; None if time runs out."""
    if not IS_WINDOWS:
        return input(prompt_for(None))
    import msvcrt

    buf, typed = "", False
    deadline = time.monotonic() + timeout_s
    shown = None
    while True:
        if msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\r", "\n"):
                print(flush=True)
                return buf
            if ch == "\x03":
                raise KeyboardInterrupt
            if ch in ("\x00", "\xe0"):  # arrow and function keys come in two parts
                msvcrt.getwch()
                continue
            if ch == "\x08":
                buf = buf[:-1]
            elif ch.isprintable():
                buf += ch
            if not typed:
                typed = True
            line = prompt_for(None) + buf
            sys.stdout.write("\r" + line + " " * 30 + "\b" * 30)
            sys.stdout.flush()
            continue
        if not typed:
            left = max(0, int(deadline - time.monotonic() + 0.999))
            if left != shown:
                shown = left
                sys.stdout.write("\r" + prompt_for(left))
                sys.stdout.flush()
            if time.monotonic() >= deadline:
                print(flush=True)
                return None
        time.sleep(0.03)


def pick_node(args, answer=None) -> str:
    """Print the ports and let the user pick one (Enter or the countdown keeps the
    default). Without a console, the default is used and printed."""
    sys.path.insert(0, str(ROOT))
    from nodebridge.ports import list_serial_ports

    remembered = _remembered()
    interactive = answer is not None or (sys.stdin is not None and sys.stdin.isatty() and not args.no_prompt)
    while True:
        ports = list_serial_ports()
        default = default_selection(ports, remembered, args.no_sim)
        print_ports(ports, remembered)
        if not interactive:
            out.tag("OK", f"Using {_label(default, ports)} (no console to ask; choose with --serial COMx)")
            return default

        def prompt_for(left):
            countdown = f"; continues in {left} s" if left is not None else ""
            return f"  Choose 1-{len(ports)}, E, N or R [Enter = {_label(default, ports)}{countdown}]: "

        while True:
            text = (answer or _console_answer)(prompt_for, args.prompt_timeout)
            choice = default if text is None else parse_choice(text, ports, default)
            if choice is None:
                print(f"  '{text.strip()}' is not on the list; type a number, a port name like COM14, E, N or R.")
                continue
            break
        if choice != RESCAN:
            return choice


def choose_node(args) -> tuple[str | None, str]:
    """(port for the bridge, or None; description). The port comes from --serial, or from
    the picker printed at start-up; an emulated Uno stands in without hardware."""
    sys.path.insert(0, str(ROOT))
    from nodebridge.ports import describe_ports

    if args.serial:
        selection = args.serial
    elif args.no_uno:
        selection = NO_NODE if args.no_sim else EMULATE
    else:
        selection = pick_node(args)
        _remember(selection)

    if selection not in (EMULATE, NO_NODE):
        port = selection
        if args.flash:
            flash_firmware(port)
        firmware = check_firmware(port)
        return port, f"Arduino Uno on {port} ({firmware or 'firmware not confirmed'})"
    if args.flash:
        raise LaunchError("--flash needs a serial port, but no Uno port was chosen.",
                          ["Pick the Uno's port in the list, or pass --serial COMx.",
                           "Ports seen: " + (", ".join(describe_ports()) or "none")])
    if selection == NO_NODE:
        return None, "none started; ESP32 nodes can still post readings"
    return "emulate://uno", "emulated Uno (no hardware); restart and pick the Uno's port to use the board"


def check_firmware(port: str) -> str | None:
    """Open the port (resetting the Uno) and look for the Shamwari boot message."""
    from nodebridge.flash import wait_for_firmware

    out.tag("....", f"Checking the Uno on {port}")
    try:
        firmware = wait_for_firmware(port, seconds=6)
    except Exception as exc:
        text = str(exc)
        hint = ("Close the Arduino IDE's Serial Monitor or any other program using the port."
                if "denied" in text.lower() or "busy" in text.lower() else "Check the USB cable.")
        raise LaunchError(f"Could not open {port}: {text}", [hint]) from exc
    if firmware:
        out.tag("OK", f"{port}: {firmware}")
    else:
        out.tag("WARN", f"The board on {port} did not answer with the Shamwari firmware.",
                "It may still run firmware/lesley_test.ino. Install the new firmware with: start.bat --flash")
    return firmware


def flash_firmware(port: str) -> None:
    from nodebridge.flash import FlashError, compile_sketch, ensure_toolchain, find_cli, upload

    cli = find_cli()
    if not cli:
        raise LaunchError("arduino-cli was not found, so the firmware cannot be uploaded.",
                          ["Install the Arduino IDE 2 (it includes arduino-cli), or upload "
                           "firmware/shamwari_uno/shamwari_uno.ino from the IDE yourself."])
    log = open_log("flash")
    try:
        out.tag("....", "Checking the Arduino toolchain (AVR core, DHT libraries)")
        ensure_toolchain(cli, log.write)
        out.tag("....", "Compiling firmware/shamwari_uno")
        out.tag("OK", compile_sketch(cli, log.write))
        out.tag("....", f"Uploading to {port}")
        upload(cli, port, log.write)
        out.tag("DONE", f"Firmware uploaded to {port}")
    except FlashError as exc:
        raise LaunchError(str(exc), [*exc.hints, f"Details: {LOGS / 'flash.log'}"]) from exc
    finally:
        log.close()


def run_system(args, info: dict) -> int:
    out.heading("Starting")
    port, already = choose_port(args)
    url = f"http://localhost:{port}/"
    if already:
        out.tag("OK", f"Shamwari is already running at {url}")
        if not args.no_browser:
            webbrowser.open(url)
        out.tag("INFO", "Nothing else to start. Use the window that started it to stop it.")
        time.sleep(4)
        return 0

    node_port, node_desc = choose_node(args)
    job = _KillOnCloseJob()
    server = Child("server", [sys.executable, "-u", str(ROOT / "run.py"), "--host", args.host, "--port", str(port)])
    sim = None
    if node_port:
        creds = INSTANCE / ("uno_emulator_device.json" if node_port.startswith("emulate://") else "uno_device.json")
        sim = Child("bridge", [sys.executable, "-u", "-m", "nodebridge", "--port", node_port,
                               "--url", f"http://127.0.0.1:{port}", "--credentials", str(creds)])
    try:
        server.start(job)
        out.tag("....", f"Starting the server on port {port}")
        wait_for_server(server, port)
        out.tag("OK", "Server is up")
        if sim:
            sim.start(job)
            out.tag("OK", f"Serial bridge running: {node_desc}")
        if not args.no_browser:
            webbrowser.open(url)

        admin = info["admin"]
        lan = _lan_ip() if args.host == "0.0.0.0" else None
        out.heading("Shamwari is running")
        rows = [("Dashboard", url)]
        if admin.get("password"):
            rows.append(("Sign in", f"{admin['username']} / {admin['password']}   (also saved in {admin['file']})"))
        elif admin.get("file"):
            rows.append(("Sign in", f"{admin['username']}; password in {admin['file']}"))
        else:
            rows.append(("Sign in", f"{admin['username']} with your password (forgot it? start.bat --reset-admin)"))
        rows.append(("Sensor node", node_desc))
        if lan:
            rows.append(("ESP32 nodes", f"SERVER_URL \"http://{lan}:{port}\" in secrets.h"))
        rows.append(("Configuration", f"{info['config']}, calibration {info['calibration']}"))
        from app.notify import summary as mail_summary

        rows.append(("Email alerts", mail_summary(INSTANCE / "mail.json")))
        rows.append(("Logs", f"{LOGS}"))
        for k, v in rows:
            print(f"  {k:<16}{v}")
        if args.host == "0.0.0.0":
            print("\n  If Windows asks about the firewall, allow private networks so the ESP32 can connect.")
        print("\n  Press Q (or Ctrl+C) to stop everything.\n", flush=True)

        while True:
            if not server.running():
                raise LaunchError(f"The server stopped unexpectedly (exit code {server.proc.returncode}).",
                                  [f"Last lines of {server.log_path}:", *tail(server.log_path)])
            if sim and not sim.running() and sim.proc is not None:
                now = time.monotonic()
                sim.restarts = [t for t in sim.restarts if now - t < 300] + [now]
                if len(sim.restarts) > 5:
                    out.tag("WARN", "The serial bridge keeps stopping; leaving it off. The server keeps running.",
                            *[f"  {line}" for line in tail(sim.log_path, 8)])
                    sim.stop()
                    sim = None
                else:
                    out.tag("WARN", "The serial bridge stopped; restarting it")
                    sim.stop()
                    time.sleep(2)
                    sim.start(job)
            key = _key_pressed()
            if key and key.lower() == "q":
                break
            time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    finally:
        for child in (sim, server):
            if child:
                child.stop()
    out.tag("OK", "Stopped. Run start.bat to start again.")
    return 0


# ---------------------------------------------------------------- main
def parse_args(argv):
    p = argparse.ArgumentParser(prog="start.bat", description="Set up (first run) and start Shamwari.",
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n\n")[2])
    p.add_argument("--serial", metavar="PORT", help="serial port of the Uno (default: auto-detect, COM6 first)")
    p.add_argument("--flash", action="store_true", help="compile and upload the Uno firmware before starting")
    p.add_argument("--no-uno", action="store_true", help="do not look for an Uno on USB")
    p.add_argument("--no-sim", action="store_true", help="no emulated Uno when no board is found")
    p.add_argument("--no-prompt", action="store_true", help="do not ask which serial port to use; take the default")
    p.add_argument("--prompt-timeout", type=float, default=15.0, metavar="S",
                   help="seconds before the port list continues with the default (default 15)")
    p.add_argument("--no-browser", action="store_true", help="do not open the dashboard in a browser")
    p.add_argument("--port", type=int, help=f"server port (default {DEFAULT_PORT}, or the next free one)")
    p.add_argument("--local-only", action="store_true", help="listen on 127.0.0.1 only; ESP32 nodes cannot connect")
    p.add_argument("--setup-only", action="store_true", help="set up or verify, then exit without starting")
    p.add_argument("--repair", action="store_true", help="reinstall packages and re-check every setup step")
    p.add_argument("--reset-admin", action="store_true", help="issue a new admin password")
    args = p.parse_args(argv)
    if args.port is not None and not (1024 <= args.port <= 65535):
        p.error("--port must be between 1024 and 65535")
    args.host = "127.0.0.1" if args.local_only else "0.0.0.0"
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        out.heading("Setup")
        check_python()
        ensure_packages(force=args.repair)
        if args.repair and SETUP_MARKER.exists():
            SETUP_MARKER.unlink()
        info = provision(args)
        if args.setup_only:
            out.tag("OK", "Setup verified. Run start.bat without --setup-only to start the system.")
            return 0
        return run_system(args, info)
    except LaunchError as exc:
        out.tag("FAIL", str(exc), *exc.hints)
        return 1
    except KeyboardInterrupt:
        out.tag("WARN", "Interrupted. Run start.bat again to continue; finished steps are not repeated.")
        return 1
    except Exception as exc:  # anything unexpected: show it plainly, keep the traceback in the log
        import traceback

        log = open_log("setup")
        traceback.print_exc(file=log)
        log.close()
        out.tag("FAIL", f"Unexpected error: {type(exc).__name__}: {exc}",
                f"Traceback saved to {LOGS / 'setup.log'}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
