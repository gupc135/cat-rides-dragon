[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Root,
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$')][string]$Task,
    [switch]$Write,
    [switch]$Rework,
    [switch]$CheckReview,
    [ValidateRange(1,86400)][int]$TimeoutSeconds = 1800
)
$ErrorActionPreference = 'Stop'
$skill = Split-Path -Parent $PSScriptRoot
$manifest = Join-Path $skill 'manifest.sha256'
if (!(Test-Path -LiteralPath $manifest -PathType Leaf)) { throw 'Missing manifest.sha256. Reinstall the skill.' }
$rows = [IO.File]::ReadAllLines($manifest)
$files = @('SKILL.md','assets/task-template.md','assets/reply.schema.json','scripts/events.py',
           'scripts/guard.py','scripts/run-codex.ps1','scripts/worker.py')
if ($rows.Count -ne $files.Count) { throw 'Incomplete manifest.' }
$sha = [Security.Cryptography.SHA256]::Create()
try {
    foreach ($name in $files) {
        $bytes = [IO.File]::ReadAllBytes((Join-Path $skill $name))
        $digest = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '')
        if ($rows -notcontains "$digest  $name") { throw "Skill version mismatch: $name" }
    }
} finally { $sha.Dispose() }
$cli = Get-Command codex.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if ($CheckReview) {
    $binary = 'not-used'
} elseif ($cli) {
    $binary = $cli.Source
} else {
    if (!(Get-Command Get-AppxPackage -ErrorAction SilentlyContinue)) {
        Import-Module "$PSHOME\Modules\Appx\Appx.psd1" -ErrorAction Stop
    }
    $pkg = Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1
    if (!$pkg) { throw 'Codex CLI not found. Check the Codex desktop app or PATH.' }
    $binary = Join-Path $pkg.InstallLocation 'app\resources\codex.exe'
}
if (!$CheckReview -and !(Test-Path -LiteralPath $binary -PathType Leaf)) { throw 'Missing codex.exe' }
$pythonExe = (Get-Command python.exe -CommandType Application -ErrorAction Stop).Source
& $pythonExe -I -B -c "import sys;sys.exit(0 if sys.version_info >= (3,13) else 1)"
if ($LASTEXITCODE -ne 0) { throw 'Please put Python 3.13+ on PATH.' }
$options = @()
if ($Write) { $options += '--write' }
if ($Rework) { $options += '--rework' }
if ($CheckReview) { $options += '--check-review' }
& $pythonExe -B -I -X utf8 (Join-Path $PSScriptRoot 'worker.py') --cli $binary --root $Root --task $Task --timeout $TimeoutSeconds @options
exit $LASTEXITCODE
