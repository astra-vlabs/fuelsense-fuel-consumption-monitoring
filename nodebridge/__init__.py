"""USB serial bridge for the Arduino Uno node.

The Uno has no network interface, so this process runs on the laptop next to the server:
it reads the firmware's checksummed lines from the serial port (COM6 on the bench),
turns each into a reading for the device API, and keeps the session, clock and retry
logic that a networked node would do itself (blueprint F4, F5).

    python -m nodebridge --port COM6
    python -m nodebridge --port emulate://uno     # a software Uno, for demos and tests
"""
