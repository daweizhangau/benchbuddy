"""Errors shown to the user as one line."""


class CompanionError(Exception):
    """Base class; `kind` is the stable name used in JSON output."""

    kind = "error"


class DeviceNotFound(CompanionError):
    kind = "not_found"


class DeviceBusy(CompanionError):
    kind = "busy"


class TransportError(CompanionError):
    """The link failed (unplugged, timed out)."""

    kind = "link"


class CommandRefused(CompanionError):
    """This app will not send that command."""

    kind = "refused"


class InstrumentError(CompanionError):
    """The instrument answered with an error."""

    kind = "instrument"


BY_KIND = {c.kind: c for c in (DeviceNotFound, DeviceBusy, TransportError, CommandRefused, InstrumentError)}
