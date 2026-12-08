"""Finding and opening the Uno's serial port."""

from __future__ import annotations

import re
from dataclasses import dataclass

# USB vendor IDs of Arduino boards and the usual USB-serial chips on Uno clones
ARDUINO_VIDS = {
    0x2341: "Arduino",
    0x2A03: "Arduino (.org)",
    0x1A86: "CH340",
    0x0403: "FTDI",
    0x10C4: "CP210x",
}
PREFERRED_PORT = "COM6"  # the bench Uno


def find_uno_ports() -> list[str]:
    """Serial ports that look like an Arduino, the bench's COM6 first."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    found = [p.device for p in list_ports.comports() if p.vid in ARDUINO_VIDS]
    return sorted(found, key=lambda d: (d.upper() != PREFERRED_PORT, d))


@dataclass(frozen=True)
class PortInfo:
    device: str
    description: str
    chip: str | None  # "FTDI", "CH340", ... when the USB vendor is a known Arduino one

    @property
    def arduino_like(self) -> bool:
        return self.chip is not None


def _port_number(device: str) -> tuple:
    m = re.search(r"(\d+)$", device)
    return (device.rstrip("0123456789").upper(), int(m.group(1)) if m else 0)


def list_serial_ports() -> list[PortInfo]:
    """Every serial port: Arduino-compatible ones first (the bench's COM6 first), then
    the rest (Bluetooth, other adapters) in port-number order."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    ports = [PortInfo(p.device, (p.description or p.device).encode("ascii", "replace").decode(),
                      ARDUINO_VIDS.get(p.vid)) for p in list_ports.comports()]
    return sorted(ports, key=lambda p: (not p.arduino_like, p.device.upper() != PREFERRED_PORT,
                                        _port_number(p.device)))


def describe_ports() -> list[str]:
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    return [f"{p.device}: {p.description}" for p in list_ports.comports()]


def open_port(name: str, baud: int = 115200, scenario: str = "demo", speed: float = 1.0):
    """A pyserial port (which resets the Uno, so a boot message follows), or the emulator."""
    if name.startswith("emulate://"):
        from .emulator import EmulatedUno

        return EmulatedUno(scenario=scenario, speed=speed)
    import serial

    port = serial.serial_for_url(name, baudrate=baud, timeout=0.2)
    port.reset_input_buffer()
    return port
