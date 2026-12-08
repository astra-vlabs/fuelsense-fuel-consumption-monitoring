"""The serial-port list shown at start-up (start.bat -> tools/launcher.py)."""

import importlib.util
from types import SimpleNamespace

import pytest

from nodebridge import ports as ports_mod
from nodebridge.ports import PortInfo

from .conftest import ROOT

UNO = PortInfo("COM14", "USB Serial Port (COM14)", "FTDI")
BT9 = PortInfo("COM9", "Standard Serial over Bluetooth link (COM9)", None)
BT12 = PortInfo("COM12", "Standard Serial over Bluetooth link (COM12)", None)


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("launcher_under_test", ROOT / "tools" / "launcher.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "NODE_CHOICE", tmp_path / "node_port.json")
    return mod


def args(**kw):
    base = dict(serial=None, no_uno=False, no_sim=False, no_prompt=False, prompt_timeout=15.0, flash=False)
    return SimpleNamespace(**{**base, **kw})


def answers(*texts):
    it = iter(texts)
    return lambda prompt_for, timeout: next(it)


def test_ports_are_listed_arduino_first(monkeypatch):
    class P(SimpleNamespace):
        pass

    fake = [P(device="COM12", description="BT", vid=None), P(device="COM14", description="USB Serial Port", vid=0x0403),
            P(device="COM9", description="BT", vid=None), P(device="COM6", description="Arduino Uno", vid=0x2341)]
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: fake)
    listed = ports_mod.list_serial_ports()
    assert [p.device for p in listed] == ["COM6", "COM14", "COM9", "COM12"]
    assert listed[1].chip == "FTDI" and not listed[2].arduino_like


def test_default_prefers_last_choice_then_arduino(launcher):
    ports = [UNO, BT9, BT12]
    assert launcher.default_selection(ports, None) == "COM14"
    assert launcher.default_selection(ports, "COM9") == "COM9"  # remembered and still present
    assert launcher.default_selection(ports, "COM6") == "COM14"  # remembered but unplugged
    assert launcher.default_selection([BT9], "emulate") == "emulate"
    assert launcher.default_selection([BT9], None) == "emulate"
    assert launcher.default_selection([BT9], None, no_sim=True) == "none"


@pytest.mark.parametrize("text, expected", [
    ("", "COM14"), ("1", "COM14"), ("2", "COM9"), (" 3 ", "COM12"), ("4", None), ("0", None),
    ("e", "emulate"), ("N", "none"), ("r", "rescan"), ("com6", "COM6"), ("COM14", "COM14"), ("banana", None),
])
def test_parse_choice(launcher, text, expected):
    assert launcher.parse_choice(text, [UNO, BT9, BT12], "COM14") == expected


def test_pick_node_prints_ports_and_takes_the_answer(launcher, monkeypatch, capsys):
    monkeypatch.setattr(ports_mod, "list_serial_ports", lambda: [UNO, BT9, BT12])
    assert launcher.pick_node(args(), answer=answers("2")) == "COM9"
    out = capsys.readouterr().out
    assert "COM14" in out and "Arduino-compatible (FTDI)" in out and "Emulated Uno" in out


def test_pick_node_retries_after_nonsense_and_rescans(launcher, monkeypatch, capsys):
    scans = iter([[BT9], [UNO, BT9]])  # the Uno is plugged in while the list is showing
    monkeypatch.setattr(ports_mod, "list_serial_ports", lambda: next(scans))
    assert launcher.pick_node(args(), answer=answers("7", "r", "1")) == "COM14"
    assert "is not on the list" in capsys.readouterr().out


def test_countdown_runs_out_on_the_default(launcher, monkeypatch):
    monkeypatch.setattr(ports_mod, "list_serial_ports", lambda: [UNO, BT9])
    assert launcher.pick_node(args(), answer=lambda prompt_for, timeout: None) == "COM14"


def test_without_a_console_the_default_is_used_and_shown(launcher, monkeypatch, capsys):
    monkeypatch.setattr(ports_mod, "list_serial_ports", lambda: [UNO, BT9])
    monkeypatch.setattr("sys.stdin", None)
    assert launcher.pick_node(args()) == "COM14"
    assert "Using 1 (COM14)" in capsys.readouterr().out


def test_choice_is_remembered(launcher, monkeypatch):
    monkeypatch.setattr(ports_mod, "list_serial_ports", lambda: [UNO, BT9])
    monkeypatch.setattr(launcher, "check_firmware", lambda port: "shamwari-uno 1.0.0")
    monkeypatch.setattr(launcher, "pick_node", lambda a: "COM9")
    port, desc = launcher.choose_node(args())
    assert port == "COM9" and launcher._remembered() == "COM9"
    monkeypatch.setattr(launcher, "pick_node", lambda a: "emulate")
    assert launcher.choose_node(args())[0] == "emulate://uno" and launcher._remembered() == "emulate"


def test_serial_flag_skips_the_list(launcher, monkeypatch):
    monkeypatch.setattr(launcher, "check_firmware", lambda port: None)
    monkeypatch.setattr(launcher, "pick_node", lambda a: pytest.fail("should not ask"))
    assert launcher.choose_node(args(serial="COM14"))[0] == "COM14"


class FakeKeyboard:
    """Stands in for msvcrt: keys become available one per poll."""

    def __init__(self, keys):
        self.keys = list(keys)

    def kbhit(self):
        return bool(self.keys)

    def getwch(self):
        return self.keys.pop(0)


@pytest.mark.parametrize("keys, expected", [
    (["2", "\r"], "2"),
    (["7", "\x08", "1", "\r"], "1"),  # backspace corrects a typo
    (["\xe0", "H", "e", "\r"], "e"),  # an arrow key (two codes) is ignored
    (["\r"], ""),  # Enter alone: the caller takes the default
])
def test_console_reader_keys(launcher, monkeypatch, capsys, keys, expected):
    monkeypatch.setitem(__import__("sys").modules, "msvcrt", FakeKeyboard(keys))
    monkeypatch.setattr(launcher, "IS_WINDOWS", True)
    assert launcher._console_answer(lambda left: "  Choose: ", 5.0) == expected


def test_console_reader_times_out_with_a_countdown(launcher, monkeypatch, capsys):
    monkeypatch.setitem(__import__("sys").modules, "msvcrt", FakeKeyboard([]))
    monkeypatch.setattr(launcher, "IS_WINDOWS", True)
    assert launcher._console_answer(lambda left: f"  Choose [continues in {left} s]: ", 1.2) is None
    shown = capsys.readouterr().out
    assert "continues in 2 s" in shown and "continues in 0 s" in shown
