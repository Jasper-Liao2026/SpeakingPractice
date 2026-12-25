# 从锁定的虚拟环境构建单后端候选版。只有开发机需要 Node、Rust 和 Python。
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$target = Join-Path $root 'src-tauri/target/t016'
$python = Join-Path $root 'backend/.venv/Scripts/python.exe'
$previousTarget = $env:CARGO_TARGET_DIR
Push-Location -LiteralPath $root
try {
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw '请先按 backend/README.md 准备锁定环境' }
    if (Test-Path -LiteralPath (Join-Path $target 'release/speech')) {
        throw '候选构建目录中存在旧版 speech 目录，请先检查构建目录。'
    }
    & "$PSScriptRoot/prepare-speech.ps1" -ModelsOnly
    & $python backend/freeze_backend.py
    if ($LASTEXITCODE -ne 0) { throw '冻结 Python 后端失败' }
    $env:CARGO_TARGET_DIR = $target
    npm run tauri -- build --config src-tauri/tauri.candidate.conf.json --features python-candidate --bundles msi -- --locked
    if ($LASTEXITCODE -ne 0) { throw '候选 MSI 构建失败' }
    & $python backend/verify_candidate.py
    if ($LASTEXITCODE -ne 0) { throw '候选 MSI 校验失败' }
} finally {
    $env:CARGO_TARGET_DIR = $previousTarget
    Pop-Location
}
