param(
    [switch]$SkipPathUpdate
)

$ErrorActionPreference = 'Stop'
$sourceRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$agentSource = Join-Path $sourceRoot 'agent'
$installRoot = Join-Path $env:LOCALAPPDATA 'Programs\Kodra'
$scriptsDir = Join-Path $installRoot 'venv\Scripts'

if (-not (Test-Path -LiteralPath (Join-Path $agentSource 'kodra\cli.py'))) {
    throw "Kodra package was not found under $agentSource. Run this installer from the Kodra checkout."
}

if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    throw 'Python Launcher (py.exe) is required. Install Python 3.11 or newer, then run this installer again.'
}

New-Item -ItemType Directory -Path $installRoot -Force | Out-Null
if (-not (Test-Path -LiteralPath (Join-Path $installRoot 'venv\Scripts\python.exe'))) {
    & py -3 -m venv (Join-Path $installRoot 'venv')
    if ($LASTEXITCODE -ne 0) { throw 'Could not create Kodra application environment.' }
}

# Copy the package into Kodra's dedicated per-user application directory so it
# no longer depends on the checkout remaining in place.
Copy-Item -Path (Join-Path $agentSource 'kodra') -Destination $installRoot -Recurse -Force
Copy-Item -LiteralPath (Join-Path $agentSource 'pyproject.toml') -Destination $installRoot -Force
$metadata = Get-Content -LiteralPath (Join-Path $agentSource 'pyproject.toml') -Raw
# The deployed source tree is self-contained at installRoot.
$null = $metadata

Push-Location $installRoot
try {
    & (Join-Path $installRoot 'venv\Scripts\python.exe') -m pip install --disable-pip-version-check --upgrade .
    if ($LASTEXITCODE -ne 0) { throw 'Kodra package installation failed.' }
} finally {
    Pop-Location
}

if (-not $SkipPathUpdate) {
    $environmentKey = Get-Item -LiteralPath 'HKCU:\Environment'
    $userPath = [string]$environmentKey.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    $pathEntries = @($userPath -split ';' | Where-Object { $_ })
    if (-not ($pathEntries | Where-Object { $_.TrimEnd('\') -ieq $scriptsDir.TrimEnd('\') })) {
        $newPath = (@($pathEntries) + $scriptsDir) -join ';'
        Set-ItemProperty -LiteralPath 'HKCU:\Environment' -Name Path -Value $newPath
    }
    $registeredPath = [string](Get-ItemProperty -LiteralPath 'HKCU:\Environment').Path
    if (-not ($registeredPath -split ';' | Where-Object { $_.TrimEnd('\') -ieq $scriptsDir.TrimEnd('\') })) {
        throw "Could not register $scriptsDir in the current user's PATH."
    }
    if (($env:Path -split ';') -notcontains $scriptsDir) { $env:Path = "$scriptsDir;$env:Path" }
}

# The per-user WindowsApps directory is already present on the default user
# PATH. This shim remains usable even when a managed shell has a stale PATH.
$windowsAppsDir = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps'
$shim = Join-Path $windowsAppsDir 'kodra.cmd'
$shimMarker = 'rem Kodra per-user command shim. Managed by Kodra installer.'
if (Test-Path -LiteralPath $windowsAppsDir) {
    if (Test-Path -LiteralPath $shim) {
        if (-not ((Get-Content -LiteralPath $shim -Raw) -like "*$shimMarker*")) {
            throw "A different command already exists at $shim; it was not overwritten."
        }
    }
    $shimText = @(
        '@echo off'
        $shimMarker
        '"%LOCALAPPDATA%\Programs\Kodra\venv\Scripts\kodra.exe" %*'
        'exit /b %ERRORLEVEL%'
    ) -join "`r`n"
    [System.IO.File]::WriteAllText($shim, $shimText, [System.Text.Encoding]::ASCII)
}

$command = Join-Path $scriptsDir 'kodra.exe'
if (-not (Test-Path -LiteralPath $command)) { throw "Installed console command not found: $command" }
& $command --version
if ($LASTEXITCODE -ne 0) { throw 'The installed Kodra command failed its startup check.' }
Write-Host "Installed Kodra for the current Windows user at $installRoot"
if (-not $SkipPathUpdate) { Write-Host 'Open a new terminal to use: kodra' }
