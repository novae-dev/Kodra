param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$KodraArgs
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $MyInvocation.MyCommand.Path
$bundledPython = Join-Path $repo 'agent\.venv\Scripts\python.exe'
if (Test-Path -LiteralPath $bundledPython) {
    & $bundledPython (Join-Path $repo 'agent\cli_main.py') @KodraArgs
} else {
    & py -3 (Join-Path $repo 'agent\cli_main.py') @KodraArgs
}
exit $LASTEXITCODE
