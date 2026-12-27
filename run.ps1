param(
  [switch]$Mock,
  [switch]$Once,
  [switch]$TestSsh,
  [string]$Config = "$PSScriptRoot\config.json",
  [switch]$PetOnly,
  [switch]$Gallery,
  [string]$Server
)

$ErrorActionPreference = "Stop"
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) { $python = "python" }
$argsList = @("-X", "utf8", "-m", "gpu_rowlet", "--config", $Config)
if ($Mock) { $argsList += "--mock" }
if ($Once) { $argsList += "--once" }
if ($TestSsh) { $argsList += "--test-ssh" }
if ($PetOnly) { $argsList += "--pet-only" }
if ($Gallery) { $argsList += "--gallery" }
if ($Server) { $argsList += @("--server", $Server) }

Push-Location $PSScriptRoot
try {
  & $python @argsList
} finally {
  Pop-Location
}
exit $LASTEXITCODE
