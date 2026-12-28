"""Links to an instrument.

A transport has `query_bytes(message, timeout) -> bytes | None` (the reply
without its closing newline; None when the message holds no query) and
`close()`. It must be safe to call from several threads.
"""


def wants_reply(message):
    """Whether any command in the message is a query."""
    return any(part.split()[0].endswith("?") for part in message.split(";") if part.strip())


class Transport:
    def query_bytes(self, message, timeout=8.0):
        raise NotImplementedError

    def query(self, message, timeout=8.0):
        """The same for replies that are text."""
        reply = self.query_bytes(message, timeout)
        return None if reply is None else reply.decode("ascii", "replace")
