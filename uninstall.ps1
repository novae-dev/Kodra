$ErrorActionPreference = 'Stop'
$installRoot = Join-Path $env:LOCALAPPDATA 'Programs\Kodra'
$scriptsDir = Join-Path $installRoot 'venv\Scripts'
$shim = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\kodra.cmd'
$shimMarker = 'rem Kodra per-user command shim. Managed by Kodra installer.'

# Remove only the exact per-user command directory registered by Kodra.
$environmentKey = Test-Path -LiteralPath 'HKCU:\Environment'
$userPath = if ($environmentKey) { [string](Get-ItemProperty -LiteralPath 'HKCU:\Environment').Path } else { '' }
$remaining = @($userPath -split ';' | Where-Object { $_ -and $_.TrimEnd('\') -ne $scriptsDir.TrimEnd('\') })
if ($environmentKey) {
    Set-ItemProperty -LiteralPath 'HKCU:\Environment' -Name Path -Value ($remaining -join ';')
}
$env:Path = @($env:Path -split ';' | Where-Object { $_ -and $_.TrimEnd('\') -ne $scriptsDir.TrimEnd('\') }) -join ';'

if (Test-Path -LiteralPath $shim) {
    if ((Get-Content -LiteralPath $shim -Raw) -like "*$shimMarker*") {
        Remove-Item -LiteralPath $shim -Force
    }
}

if (Test-Path -LiteralPath $installRoot) {
    $resolvedTarget = (Resolve-Path -LiteralPath $installRoot).Path
    $expectedRoot = Join-Path $env:LOCALAPPDATA 'Programs\Kodra'
    if ($resolvedTarget.TrimEnd('\') -ne $expectedRoot.TrimEnd('\')) {
        throw "Refusing to remove unexpected path: $resolvedTarget"
    }
    Remove-Item -LiteralPath $resolvedTarget -Recurse -Force
}

Write-Host 'Kodra application files, its command shim, and its user PATH entry were removed. Workspace files and Credential Manager entries were kept.'
