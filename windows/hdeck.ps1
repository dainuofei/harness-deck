$hd = Join-Path $PSScriptRoot 'hd.ps1'
if ($MyInvocation.ExpectingInput) {
    $input | & $hd @args
} else {
    & $hd @args
}
exit $LASTEXITCODE
