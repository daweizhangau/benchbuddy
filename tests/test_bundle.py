"""How the commands find the app, from the source folder and inside the app with everything in it."""

import importlib
import sys

from benchbuddy import bridge


def test_the_source_folder_uses_the_app_built_there():
    assert not bridge.BUNDLED and bridge.APP.parts[-2:] == ("dist", "BenchBuddy.app")


def test_the_bundled_command_uses_the_app_it_is_in(monkeypatch, tmp_path):
    program = tmp_path / "BenchBuddy.app/Contents/MacOS/benchbuddy"
    program.parent.mkdir(parents=True)
    program.touch()
    link = tmp_path / "benchbuddy"
    link.symlink_to(program)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(link))
    try:
        assert importlib.reload(bridge).APP == (tmp_path / "BenchBuddy.app").resolve()
    finally:
        monkeypatch.undo()
        importlib.reload(bridge)
