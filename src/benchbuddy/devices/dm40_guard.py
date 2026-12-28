"""Which SCPI commands this app is willing to send to a DM40.

The meter's calibration cannot be redone at home, so this is a list of what is
allowed, not of what is forbidden: anything unknown is refused. OpenDM40 keeps
firmware upload, restart, raw register and converter test commands under DBG:
and DIAG. None of those is sent, except the two in _EXACT. Checked against docs/manual/scpi-reference.md
and firmware/src/scpi.rs of OpenDM40 0.4.1.
"""

import re

from ..errors import CommandRefused

MAX_MESSAGE = 256  # bytes the meter accepts at once
MAX_COMMAND = 64

_ROOTS = set(
    """*IDN *CLS *OPC *ESR *STB
    SYST SYSTEM STAT STATUS UNIT CONF CONFIGURE MEAS MEASURE READ FETC FETCH INIT INITIATE ABOR ABORT
    SENS SENSE VOLT VOLTAGE CURR CURRENT RES RESISTANCE FRES FRESISTANCE CAP CAPACITANCE FREQ FREQUENCY
    TEMP TEMPERATURE POW POWER RATE FUNC FUNCTION CALC CALCULATE DISP DISPLAY
    RUN STOP SING SINGLE DIG DIGITIZE TRIG TRIGGER TIM TIMEBASE CHAN CHANNEL CHAN1 CHANNEL1
    ACQ ACQUIRE SCOP SCOPE WAV WAVEFORM DEC DECODE SOUR SOURCE OUTP OUTPUT GEN GENERATOR
    INR INRUSH LOG MMEM MMEMORY""".split()
)
# Asks which page the meter shows; presses its AUTO key. In firmware/src/app.rs
# a side key can only cancel a dialog (firmware install, power off), not confirm.
_EXACT = {"DBG:VIEW?", "DBG:KEY 2"}
# Settings that change the meter's own corrections: may be read, not set.
_READ_ONLY = {"CAL", "CALIBRATE", "CALIBRATION", "ZERO", "PHAS", "PHASE", "GAIN"}
_TEMP = {"TEMP", "TEMPERATURE"}
_OFFSET = {"OFFS", "OFFSET"}
# The one command that changes the meter's disk: a screenshot, recording or scope capture, by its whole name.
_DELETE = re.compile(r'MMEM:DEL "(?:(?:SHOTS/)?S\d+\.BMP|(?:LOGS/)?(?:LOG|FAST)\d+\.DLG|(?:SCOPE/)?SCOP\d+\.DLG)"', re.ASCII)


def check(message):
    """Raise CommandRefused unless every command in `message` is allowed."""
    if not message.strip():
        raise CommandRefused("Empty command.")
    if len(message) > MAX_MESSAGE:
        raise CommandRefused(f"The message is longer than {MAX_MESSAGE} characters.")
    if not re.fullmatch(r"[\x20-\x7e]*", message):
        raise CommandRefused("Only plain text on one line can be sent.")
    for command in message.split(";"):
        command = command.strip().upper()
        if not command or command in _EXACT or _DELETE.fullmatch(command):
            continue
        if len(command) > MAX_COMMAND:
            raise CommandRefused(f"A command is longer than {MAX_COMMAND} characters.")
        header = command.split(" ", 1)[0]
        query = header.endswith("?")
        parts = [p for p in header.rstrip("?").split(":") if p]
        if not parts or parts[0] not in _ROOTS:
            raise CommandRefused(f"This app does not send {header}: it is not on the list of safe commands.")
        if query:
            continue
        if parts[0] in ("MMEM", "MMEMORY"):
            raise CommandRefused("This app changes no files on the meter. It can only delete a screenshot, recording or scope capture.")
        if _READ_ONLY.intersection(parts) or (_TEMP.intersection(parts) and _OFFSET.intersection(parts)):
            raise CommandRefused(f"This app does not send {header}: it would change the meter's corrections.")
