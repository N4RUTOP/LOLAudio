import ctypes
import io
import sys
from types import SimpleNamespace

from main import _attach_console


def test_frozen_redirected_console_supports_chinese(monkeypatch):
    output = io.BytesIO()
    stream = io.TextIOWrapper(output, encoding="cp1252")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(
        kernel32=SimpleNamespace(AttachConsole=lambda _: 0)), raising=False)
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "stderr", stream)

    _attach_console()
    sys.stdout.write("选择语音：韩语 / 日语 / 英语")
    sys.stdout.flush()

    assert output.getvalue().decode("utf-8") == "选择语音：韩语 / 日语 / 英语"
