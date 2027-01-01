"""A serial line as a voltage over time, for the simulated scope."""


def line(data, baud, low=0.0, high=3.3, bits=8, parity=None, stop=1, invert=False, start=0.0):
    """volts(t): rests high, and sends `data` from `start` on."""
    sent = []
    for value in data:
        d = [value >> i & 1 for i in range(bits)]
        p = {None: [], "even": [sum(d) % 2], "odd": [1 - sum(d) % 2]}[parity]
        sent += [0, *d, *p, *[1] * stop]

    def volts(t):
        i = (t - start) * baud
        bit = sent[int(i)] if 0 <= i < len(sent) else 1
        return high if bit != invert else low

    return volts
