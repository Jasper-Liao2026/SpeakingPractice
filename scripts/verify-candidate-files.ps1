# Windows PowerShell 5.1+. Read only. Never installs or starts the application.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string] $Msi,
    [Parameter(Mandatory)][string] $InstallDir
)
$ErrorActionPreference = 'Stop'
$manifest = [IO.Path]::ChangeExtension($Msi, '.files.json')
$expected = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
$checksum = (Get-FileHash -LiteralPath $Msi -Algorithm SHA256).Hash
if ($checksum -ne $expected.msi) { throw 'MSI checksum mismatch' }
$root = Get-Item -LiteralPath $InstallDir
if (-not $root.PSIsContainer) { throw 'Expected an installation directory' }
$prefix = $root.FullName.TrimEnd('\', '/') + '\'
$files = @(Get-ChildItem -LiteralPath $root.FullName -File -Recurse -Force)
$entries = @($expected.files.PSObject.Properties)
if ($files.Count -ne $entries.Count) { throw 'Unexpected installed file count' }
foreach ($name in 'speaking-practice.exe', 'backend/sp-backend.exe', 'backend/manifest.json') {
    if (-not $expected.files.$name) { throw "Missing candidate entry: $name" }
}
foreach ($file in $files) {
    $name = $file.FullName.Substring($prefix.Length).Replace('\', '/')
    if ((Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash -ne $expected.files.$name) {
        throw "Installed file mismatch: $name"
    }
}
[ordered]@{
    os = [Environment]::OSVersion.VersionString
    x64 = [Environment]::Is64BitOperatingSystem
    msiSha256 = $checksum
    filesVerified = $files.Count
    installedBytes = ($files | Measure-Object -Property Length -Sum).Sum
} | ConvertTo-Json
