# Run from a trusted checkout. All Python files stay inside this checkout.
$ErrorActionPreference = 'Stop'
$venv = Join-Path $PSScriptRoot '.venv'
$python = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    if (Test-Path -LiteralPath $venv) { throw "Existing path preserved: $venv" }
    & python.exe -I -m venv $venv
    if ($LASTEXITCODE) { throw 'Could not create .venv. Check python.exe on PATH.' }
}
& $python -I -m pip install --only-binary=:all: 'pywinpty>=3.1.2,<4' 'pyte==0.8.2'
if ($LASTEXITCODE) { throw 'Could not install Windows dependencies.' }
& $python -I -c 'import winpty, pyte'
if ($LASTEXITCODE) { throw 'Cannot load the Windows terminal libraries.' }

$bin = Join-Path $PSScriptRoot 'windows'
& (Join-Path $bin 'hd.ps1') doctor --json
if ($LASTEXITCODE) { throw 'hd doctor failed.' }
Write-Host "Add $bin to your user PATH, or use .\windows\hd.ps1 directly."
