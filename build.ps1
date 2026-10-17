# 打包为 Windows 程序：
#   .\build.ps1            生成 dist\LOLAudio\LOLAudio.exe（文件夹版，启动快）
#   .\build.ps1 -OneFile   生成 dist\LOLAudio.exe（单文件版）
param([switch]$OneFile)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    python -m venv .venv
}
& $py -m pip install --disable-pip-version-check -q -r requirements.txt -r requirements-dev.txt
if ($LASTEXITCODE -ne 0) { throw "安装依赖失败" }

& $py tools\make_icon.py assets\icon.ico
if ($LASTEXITCODE -ne 0) { throw "生成图标失败" }

$env:LOLAUDIO_ONEFILE = if ($OneFile) { "1" } else { "0" }
try {
    & $py -m PyInstaller --noconfirm --clean LOLAudio.spec
    if ($LASTEXITCODE -ne 0) { throw "打包失败" }
} finally {
    Remove-Item Env:LOLAUDIO_ONEFILE -ErrorAction SilentlyContinue
}

if ($OneFile) {
    Write-Host "完成：dist\LOLAudio.exe"
} else {
    Write-Host "完成：dist\LOLAudio\LOLAudio.exe"
}
