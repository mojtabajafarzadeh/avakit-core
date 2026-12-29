"""Cross-platform helper tests for the engine supervisor (Windows/macOS compatibility)."""
from __future__ import annotations

from pathlib import Path

from avakit.infrastructure import supervisor


def test_resolve_engine_executable_uses_exe_on_windows(tmp_path):
    (tmp_path / "engine-echo.exe").write_bytes(b"exe")
    resolved = supervisor.resolve_engine_executable(tmp_path, "engine-echo", windows=True)
    assert resolved.name == "engine-echo.exe"
    assert resolved == tmp_path / "engine-echo.exe"


def test_resolve_engine_executable_falls_back_to_plain_name(tmp_path):
    (tmp_path / "engine-echo").write_bytes(b"bin")
    resolved = supervisor.resolve_engine_executable(tmp_path, "engine-echo", windows=True)
    assert resolved.name == "engine-echo"
    resolved_posix = supervisor.resolve_engine_executable(tmp_path, "engine-echo", windows=False)
    assert resolved_posix.name == "engine-echo"


def test_resolve_engine_executable_keeps_explicit_exe(tmp_path):
    (tmp_path / "tool.exe").write_bytes(b"exe")
    resolved = supervisor.resolve_engine_executable(tmp_path, "tool.exe", windows=True)
    assert resolved.name == "tool.exe"


def test_spawn_options_hide_windows_console_and_use_process_group_on_posix():
    posix = supervisor._spawn_options(windows=False)
    assert posix == {"start_new_session": True}
    win = supervisor._spawn_options(windows=True)
    assert win == {"creationflags": 0x08000000}


def test_kill_process_windows_calls_proc_kill_without_killpg(monkeypatch):
    class FakeProc:
        pid = 1234
        killed = False

        def kill(self):
            self.killed = True

    def fail_killpg(*_args, **_kwargs):
        raise AssertionError("os.killpg must not be used on Windows")

    monkeypatch.setattr(supervisor.os, "killpg", fail_killpg)
    proc = FakeProc()
    supervisor._kill_process(proc, windows=True)
    assert proc.killed is True


def test_engine_env_includes_windows_and_posix_variables(monkeypatch):
    for key in (
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "COMSPEC",
        "PATHEXT",
        "PROGRAMDATA",
        "SYSTEMDRIVE",
        "BINA_SEQUENTIAL",
    ):
        monkeypatch.setenv(key, f"value-{key}")
    env = supervisor._engine_env()
    for key in (
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "COMSPEC",
        "PATHEXT",
        "PROGRAMDATA",
        "SYSTEMDRIVE",
        "BINA_SEQUENTIAL",
    ):
        assert env[key] == f"value-{key}"
    assert "UNRELATED_SECRET_VARIABLE" not in env
