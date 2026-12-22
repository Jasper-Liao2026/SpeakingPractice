# Windows PowerShell 5.1+. Run from a copy of the entire speech-probe folder.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$manifest = Get-Content -LiteralPath (Join-Path $root 'sha256.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$files = @(Get-ChildItem -LiteralPath $root -Recurse -File -Force)
$entries = @($manifest.PSObject.Properties)
if ($entries.Count -ne $files.Count - 1) { throw 'Unexpected file count' }
foreach ($file in $files) {
    $name = $file.FullName.Substring($root.Length + 1).Replace('\', '/')
    if ($name -eq 'sha256.json') { continue }
    if ($file.Extension -eq '.cjs' -or $file.Name -eq 'node.exe') { throw 'Unexpected Node runtime' }
    if ((Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash -ne $manifest.$name) {
        throw "Hash mismatch: $name"
    }
}
$exe = Join-Path $root 'speech-probe.exe'
$oldPath = $env:Path
try {
    $env:Path = Join-Path $env:SystemRoot 'System32'
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $runtime = & $exe --runtime
    if ($LASTEXITCODE -ne 0) { throw 'Runtime check failed' }
    $runtimeMs = $timer.ElapsedMilliseconds
    $timer.Restart()
    $result = & $exe
    if ($LASTEXITCODE -ne 0) { throw 'Model check failed' }
    $elapsedMs = $timer.ElapsedMilliseconds
    $data = $result | ConvertFrom-Json
    if ($data.sherpa -ne '1.12.36' -or $data.ttsHz -ne 24000 -or $data.ttsFrames -le 0 -or
        $data.inputFrames -ne 160000 -or $data.inputHz -ne 16000 -or
        $data.silenceSegments -ne 0 -or $data.speechSegments -ne 1 -or
        $data.transcript -notmatch 'Yesterday I go shopping') { throw 'Unexpected model result' }
    $left = Get-Process -Name speech-probe -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }
    if ($left) { throw 'Model process did not exit' }
    [ordered]@{
        os = [Environment]::OSVersion.VersionString
        x64 = [Environment]::Is64BitOperatingSystem
        filesVerified = $entries.Count
        bundleBytes = ($files | Measure-Object -Property Length -Sum).Sum
        runtimeMs = $runtimeMs
        elapsedMs = $elapsedMs
        runtime = ($runtime | ConvertFrom-Json)
        result = $data
    } | ConvertTo-Json -Depth 4
} finally {
    $env:Path = $oldPath
}
