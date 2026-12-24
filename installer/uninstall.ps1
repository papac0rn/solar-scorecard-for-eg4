# Removes Solar Scorecard for EG4. Your settings and downloaded solar data stay unless you say otherwise.
param(
    [string]$InstallDir = $PSScriptRoot,
    [switch]$Yes,             # don't ask anything
    [switch]$DeleteData,      # with -Yes: delete settings and data too
    [switch]$KeepLinks        # leave the shortcuts, daily task and saved login (used for testing)
)
$ErrorActionPreference = 'Stop'
$title = 'Solar Scorecard for EG4'
try {
    if (-not (Test-Path (Join-Path $InstallDir 'installed.json'))) { throw "$title is not installed in $InstallDir." }
    if (-not $Yes) {
        if ((Read-Host "Remove $title from this computer? [y/N]") -notmatch '^\s*y') { Write-Host 'Nothing was changed.'; exit 0 }
        Write-Host 'Your downloaded solar history goes back further than EG4 keeps it. Once deleted it may be gone for good.'
        $DeleteData = (Read-Host 'Delete that history and your settings too? [y/N]') -match '^\s*y'
    }
    $main = Join-Path $InstallDir 'app\main.py'
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf($main, [StringComparison]::OrdinalIgnoreCase) -ge 0 } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 1
    if (-not $KeepLinks) {
        Unregister-ScheduledTask -TaskName "$title update" -Confirm:$false -ErrorAction SilentlyContinue
        $vpy = Join-Path $InstallDir 'venv\Scripts\python.exe'
        if (Test-Path $vpy) { & $vpy -I $main clear-login }
        Remove-Item (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Solar Scorecard for EG4.lnk') -ErrorAction SilentlyContinue
        $menu = Join-Path ([Environment]::GetFolderPath('Programs')) $title
        if (Test-Path $menu) { Remove-Item $menu -Recurse -Force }
    }
    $parts = @('app', 'app-new', 'venv', 'dashboard')
    if ($DeleteData) {
        $parts += 'data', 'config'
        $parts += Get-ChildItem $InstallDir -Directory -Filter 'data-previous-*' | ForEach-Object { $_.Name }
    }
    foreach ($p in $parts) {
        $path = Join-Path $InstallDir $p
        if (Test-Path $path) { Remove-Item $path -Recurse -Force }
    }
    Remove-Item (Join-Path $InstallDir 'installed.json'), (Join-Path $InstallDir 'uninstall.ps1') -Force -ErrorAction SilentlyContinue
    Set-Location $env:TEMP
    if (-not (Get-ChildItem $InstallDir -Force)) { Remove-Item $InstallDir }
    Write-Host ''
    Write-Host ('Removed.' + $(if (-not $DeleteData) { " Your data and settings are still in $InstallDir. Installing again picks them up." }))
    if (-not $Yes) { Read-Host 'Press Enter to close' | Out-Null }
    exit 0
}
catch {
    Write-Host "Stopped: $($_.Exception.Message)" -ForegroundColor Yellow
    if (-not $Yes) { Read-Host 'Press Enter to close' | Out-Null }
    exit 1
}
