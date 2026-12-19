[CmdletBinding()]
param(
    [string]$SkillsDir = (Join-Path $env:USERPROFILE '.gemini\config\skills'),
    [switch]$Check,
    [switch]$Update
)
$ErrorActionPreference = 'Stop'
if ($Check -and $Update) { throw 'Choose -Check or -Update.' }
$source = Join-Path $PSScriptRoot 'skills\cat-rides-dragon'
$dest = Join-Path $SkillsDir 'cat-rides-dragon'
$files = @('SKILL.md','assets/task-template.md','assets/reply.schema.json','scripts/events.py',
           'scripts/guard.py','scripts/run-codex.ps1','scripts/worker.py')

function Test-DragonFiles([string]$Folder) {
    $index = Join-Path $Folder 'manifest.sha256'
    if (![IO.File]::Exists($index)) { throw "Missing manifest: $index" }
    $rows = [IO.File]::ReadAllLines($index)
    if ($rows.Count -ne $files.Count) { throw "Invalid manifest: $index" }
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        foreach ($name in $files) {
            $path = Join-Path $Folder $name
            if ((Get-Item -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "Linked file: $path"
            }
            $hash = [BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes($path))).Replace('-', '')
            if ($rows -notcontains "$hash  $name") { throw "Checksum mismatch: $name" }
        }
    } finally { $sha.Dispose() }
}

Test-DragonFiles $source
if ($Check) { Write-Output 'All seven skill files match the source manifest.'; exit 0 }
if (Test-Path -LiteralPath $dest) {
    if (!$Update) { throw 'Already installed. Review the changes and use -Update if appropriate.' }
    foreach ($dir in @($dest,(Join-Path $dest 'scripts'),(Join-Path $dest 'assets'),(Join-Path $dest 'manifest.sha256'))) {
        if ((Get-Item -LiteralPath $dir).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Linked destination: $dir"
        }
    }
    Test-DragonFiles $dest
}
foreach ($name in ($files + 'manifest.sha256')) {
    $target = Join-Path $dest $name
    [IO.Directory]::CreateDirectory((Split-Path -Parent $target)) | Out-Null
    Copy-Item -LiteralPath (Join-Path $source $name) -Destination $target
}
Test-DragonFiles $dest
Write-Output 'Installed cat-rides-dragon. Start a new Antigravity chat.'
