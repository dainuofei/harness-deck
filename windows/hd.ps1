$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Run install.ps1 in the Harness Deck checkout first.'
}
$deck = Join-Path $root 'core\deck.py'
if ($MyInvocation.ExpectingInput) {
    $OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $input | & $python -B -E -X utf8 $deck @args
} else {
    & $python -B -E -X utf8 $deck @args
}
exit $LASTEXITCODE
