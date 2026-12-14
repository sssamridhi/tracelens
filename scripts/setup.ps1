# One-shot setup for a new Windows machine: virtualenv, dependencies, embedded test PostgreSQL,
# full test run. Safe to re-run. Usage: powershell -ExecutionPolicy Bypass -File scripts/setup.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { $python = Get-Command py -ErrorAction SilentlyContinue }
if (-not $python) { Write-Error "Python 3.10+ is required and was not found on PATH (https://www.python.org/downloads/)"; exit 1 }
$version = & $python.Source -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ([version]$version -lt [version]"3.10") { Write-Error "Python $version found; 3.10 or newer is required"; exit 1 }
Write-Host "Using Python $version at $($python.Source)"

if (-not (Test-Path ".venv")) {
    & $python.Source -m venv .venv
    Write-Host "Created .venv"
}
$venvPython = Join-Path ".venv" "Scripts\python.exe"

& $venvPython -m pip install --upgrade pip --quiet
& $venvPython -m pip install -e ".[dev,localdb]" --quiet
Write-Host "Installed tracelens with dev + localdb extras"

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example (edit TRACELENS_DATABASE_URL if you run the API locally)"
}

Write-Host "Running lint, type-check and the full test suite (the first run starts an embedded PostgreSQL)..."
& $venvPython -m ruff check .
& $venvPython -m ruff format --check .
& $venvPython -m mypy
& $venvPython -m pytest -q
if ($LASTEXITCODE -ne 0) { Write-Error "Tests failed; see output above"; exit $LASTEXITCODE }

Write-Host ""
Write-Host "Ready. Activate with:  .venv\Scripts\activate"
Write-Host "Then e.g.:  uvicorn tracelens.main:app --reload   (needs a PostgreSQL in .env)"
Write-Host "Or with Docker:  docker compose up --build"
