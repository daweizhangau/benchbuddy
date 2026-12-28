import pytest

from benchbuddy.devices import dm40, dm40_guard
from benchbuddy.errors import CommandRefused


@pytest.mark.parametrize("message", [
    "DBG:RESET", "dbg:uplo:beg 1,2", ":DBG:UPDATE", "::DBG:LOADER", "DBG:POW:POKE 1,2", "DBG:PING?", "DIAG?",
    "DBG:KEY 1", "DBG:KEY 0", "DBG:KEY 2,1000", "DBG:KEY  2", "DBG:KEY 20", "DBG:KEY", "DBG:VIEW", "DBG:VIEW? 1", "DBG:TAP 1,1",
    "DBG:KEY 2;DBG:RESET", "READ?;DBG:RESET", "READ? ; :dbg:recover", "READ?\nDBG:RESET", "READ?\rDBG:RESET", "READ?\tDBG", "\x0bDBG:RESET",
    "POW:ZERO", "SENS:POW:ZERO CLE", "POWer:VOLTage:CALibrate", "POW:VOLT:CAL DEF", "POW:PHAS 3", "SENS:POW:PHAS:CAL",
    "TEMP:OFFS 2", "SENSe:TEMPerature:OFFSet 1", 'MMEM:DEL "X"', 'MMEM:DEL "INFO/CALIB.BIN"', 'MMEM:DEL "CALIB.BIN"', "MMEM:DEL",
    'MMEM:DEL "S*.BMP"', "MMEM:DEL S000.BMP",
    'MMEM:DEL "SHOTS/LOG001.DLG"', 'MMEM:DEL "LOGS/../S000.BMP"', 'MMEM:DEL "S000.BMP" 1', 'MMEM:DEL "LOG001.CSV"',
    'MMEM:DEL "S000.BMP";DBG:RESET', 'MMEMORY:DELETE "S000.BMP"', "FOO", "*TST?", "", "   ", "?", ":;",
    "CONF:VOLT " + "1" * 60, "READ?;" * 60,
])
def test_refused(message):
    with pytest.raises(CommandRefused):
        dm40_guard.check(message)


@pytest.mark.parametrize("message", [
    "*IDN?", "READ?", "CONF:VOLT:DC 6", "sens:volt:rang:auto on", "VOLT:OFFS?", "POW:PHAS?", "TEMP:OFFS?",
    "DBG:VIEW?", "DBG:KEY 2", "SOUR:VOLT:OFFS 1", "MMEM:CAT?", 'MMEM:DEL "SHOTS/S000.BMP"', 'MMEM:DEL "S001.BMP"', 'MMEM:DEL "LOGS/LOG001.DLG"',
    'MMEM:DEL "LOGS/FAST001.DLG"', 'MMEM:DEL "SCOPE/SCOP000.DLG"', "RUN;:TRIG:STAT?", dm40._READ,
])
def test_allowed(message):
    dm40_guard.check(message)
