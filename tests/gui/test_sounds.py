"""The signals and the constant tone of the hot plate."""

import pytest


def test_sounds(monkeypatch):
    pytest.importorskip("PySide6")
    import wave

    from benchbuddy.gui import sounds

    started, beeps = [], []
    monkeypatch.setattr(sounds.shutil, "which", lambda name: "/bin/player" if name == "aplay" else None)
    monkeypatch.setattr(sounds.QProcess, "startDetached", lambda *a: started.append(a) or True)
    monkeypatch.setattr(sounds.QApplication, "beep", lambda: beeps.append(1))
    s = sounds.Sounds()
    for name in sounds.TONES:
        s.play(name)
    assert len(started) == 3 and not beeps
    with wave.open(started[0][1][0]) as f:
        assert 0.5 < f.getnframes() / f.getframerate() < 1
    s.on = False
    s.play("hot")
    assert len(started) == 3
    s.on, s._player = True, None
    s.play("hot")
    assert beeps == [1]


def test_constant_tone():
    pytest.importorskip("PySide6")
    import numpy as np

    from benchbuddy.gui import sounds

    assert [round(sounds.tone_hz(t)) for t in (0, 25, 350, 400)] == [262, 262, 1048, 1048]
    s = sounds.Sounds()

    def heard():
        """Main frequency and peak of half a second, after it settled."""
        for _ in range(60):
            s._tone.render(sounds.BLOCK)
        x = np.concatenate([s._tone.render(sounds.BLOCK) for _ in range(10)]).astype(float)
        assert abs(np.diff(x)).max() < 9000  # no clicks
        return np.abs(np.fft.rfft(x)).argmax() * sounds.RATE / len(x), abs(x).max()

    s.hum(60)
    assert s._tone._stream is None
    s.hum(70)
    low, quiet = heard()
    s.hum(300)
    high, most = heard()
    assert abs(low - sounds.tone_hz(70)) < 3 and abs(high - sounds.tone_hz(300)) < 3 and high > 2 * low
    assert 0 < quiet < most / 4 and most < 500  # quiet by default; the signals are at 16000
    s.hum(400)
    assert heard()[1] <= most + 5  # the slider sets the most it gets
    s.set_volume(100)
    assert 5000 < heard()[1] < 12000
    s._player = "true"
    s.play("hot")
    assert heard()[1] == 0  # out of the way of the signal
    s._tone._quiet_until = 0
    s.mute(True)
    assert s._tone._stream is None
    s.hum(300)
    s.play("hot")
    assert s._tone._stream is None
    again = sounds.Sounds()
    assert again.on and again.volume == 100  # only the volume is remembered
    again.set_volume(0)
    again.hum(300)
    assert again._tone._stream is None


def test_tone_through_a_program(tmp_path):
    pytest.importorskip("PySide6")
    import time

    from benchbuddy.gui import sounds

    out = tmp_path / "raw"
    tone = sounds.Tone()
    tone._to_level = 0.1
    stream = sounds.PipeStream(tone.render, ("sh", "-c", f"exec cat > '{out}'"))
    time.sleep(0.5)
    stream.close()
    assert 0.3 < out.stat().st_size / 2 / sounds.RATE < 1  # as fast as it is played, not faster
    stream = sounds.PipeStream(tone.render, ("true",))  # a player that ends does no harm
    time.sleep(0.2)
    stream.close()
