# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 打包配置，由 build.ps1 调用（设置环境变量 LOLAUDIO_ONEFILE=1 生成单文件版）
import os

ONEFILE = os.environ.get("LOLAUDIO_ONEFILE") == "1"

# 程序用不到的 Qt 组件：虚拟键盘插件会连带 Qt Quick/QML，另有软件 OpenGL、PDF 插件与 Qt 的 OpenSSL
EXCLUDE = (
    "opengl32sw.dll", "qtvirtualkeyboardplugin", "qt6virtualkeyboard", "qt6quick", "qt6qml",
    "qt6opengl", "qt6pdf", "qpdf.dll", "qdirect2d", "qtuiotouchplugin", "qnetworklistmanager",
    "qopensslbackend", "qcertonlybackend", "libcrypto-3-x64", "libssl-3-x64",
)


def keep(entry):
    name = os.path.basename(entry[0]).lower()
    return not any(x in name for x in EXCLUDE)


a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest"],
    noarchive=False,
)
a.binaries = [b for b in a.binaries if keep(b)]
a.datas = [d for d in a.datas if keep(d)]
pyz = PYZ(a.pure)

if ONEFILE:
    exe = EXE(
        pyz, a.scripts, a.binaries, a.datas, [],
        name="LOLAudio", icon="assets/icon.ico", console=False,
        debug=False, strip=False, upx=False, runtime_tmpdir=None,
    )
else:
    exe = EXE(
        pyz, a.scripts, [],
        exclude_binaries=True, name="LOLAudio", icon="assets/icon.ico", console=False,
        debug=False, strip=False, upx=False,
    )
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="LOLAudio")
