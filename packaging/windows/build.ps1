[CmdletBinding()]
param(
    [switch]$StageOnly,
    [switch]$SkipWebViewSmoke,
    [switch]$SkipPortable,
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = "python"
}

$BuildArgs = @("-u", (Join-Path $PSScriptRoot "build.py"))
if ($StageOnly) { $BuildArgs += "--stage-only" }
if ($SkipWebViewSmoke) { $BuildArgs += "--skip-webview-smoke" }
if ($SkipPortable) { $BuildArgs += "--skip-portable" }
if ($SkipInstaller) { $BuildArgs += "--skip-installer" }

& $PythonExe @BuildArgs
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
