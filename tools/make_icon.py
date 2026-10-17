"""生成打包用的 .ico 图标：python tools/make_icon.py assets/icon.ico"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QBuffer, QIODevice  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402

from lolaudio.gui.icons import render_icon  # noqa: E402


def png_bytes(size: int) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    render_icon(size).save(buf, "PNG")
    return bytes(buf.data())


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "assets/icon.ico")
    out.parent.mkdir(parents=True, exist_ok=True)
    app = QGuiApplication(sys.argv[:1])  # 绘图需要 QGuiApplication 实例
    images = [(s, png_bytes(s)) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)]
    del app
    offset = 6 + 16 * len(images)
    entries, data = b"", b""
    for size, png in images:
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset + len(data))
        data += png
    out.write_bytes(struct.pack("<HHH", 0, 1, len(images)) + entries + data)
    print(f"已生成 {out}")


if __name__ == "__main__":
    main()
