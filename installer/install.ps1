# Installs or updates Solar Scorecard for EG4 for the current Windows user. No administrator rights needed.
# Settings and downloaded solar data are never touched, so running it again is safe.
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'SolarScorecard'),
    [switch]$Yes,           # answer yes to every question
    [switch]$NoShortcuts,
    [switch]$NoTask,
    [switch]$NoLaunch
)
$ErrorActionPreference = 'Stop'
$source   = Split-Path -Parent $PSScriptRoot
$app      = Join-Path $InstallDir 'app'
$venv     = Join-Path $InstallDir 'venv'
$taskName = 'Solar Scorecard for EG4 update'
$title    = 'Solar Scorecard for EG4'

function Confirm-Step([string]$Question) {
    if ($Yes) { return $true }
    $a = Read-Host "$Question [Y/n]"
    return ($a -eq '' -or $a -match '^\s*y')
}

# A normal python.org Python, 3.13 or 3.14, with its window toolkit. The Microsoft Store one keeps its files
# where other programs can't see them, so it is skipped.
function Find-Python {
    $found = @()
    foreach ($hive in 'HKCU:\Software\Python\PythonCore', 'HKLM:\Software\Python\PythonCore') {
        foreach ($v in '3.13', '3.14') {
            $k = Get-ItemProperty -Path "$hive\$v\InstallPath" -ErrorAction SilentlyContinue
            if ($k) { $found += Join-Path $k.'(default)' 'python.exe' }
        }
    }
    foreach ($v in '313', '314') {
        $found += Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\python.exe"
        $found += Join-Path $env:ProgramFiles "Python$v\python.exe"
    }
    foreach ($exe in $found) {
        if ($exe -like '*WindowsApps*' -or -not (Test-Path $exe)) { continue }
        & $exe -I -c "import sys, tkinter, venv; sys.exit(0 if sys.maxsize > 2**32 and (3, 13) <= sys.version_info < (3, 15) else 1)" | Out-Null
        if ($LASTEXITCODE -eq 0) { return $exe }
    }
    return $null
}

try {
    Write-Host ''
    Write-Host "  $title"
    Write-Host "  Folder: $InstallDir"
    Write-Host ''
    if ([Environment]::OSVersion.Version.Major -lt 10) { throw 'This needs Windows 10 or 11.' }

    $python = Find-Python
    if (-not $python) {
        Write-Host 'This needs Python, a free program from python.org. It is not on this computer yet.'
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            throw 'Install Python 3.13 from https://www.python.org/downloads/windows/ and then run Install.bat again.'
        }
        if (-not (Confirm-Step 'Download and install Python 3.13 now?')) { throw 'Python is needed. Nothing was installed.' }
        & winget install --id Python.Python.3.13 -e --source winget --scope user --silent --accept-source-agreements --accept-package-agreements | Out-Host
        $python = Find-Python
        if (-not $python) { throw 'Python did not install. Get it from https://www.python.org/downloads/windows/ and run Install.bat again.' }
    }
    Write-Host "Using Python at $python"

    # Close this program's own background report page, so its files can be replaced
    $mine = Join-Path $app 'main.py'
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf($mine, [StringComparison]::OrdinalIgnoreCase) -ge 0 } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

    New-Item -ItemType Directory -Force $InstallDir | Out-Null
    $vpy = Join-Path $venv 'Scripts\python.exe'
    $works = $false
    if (Test-Path $vpy) { & $vpy -I -c 'import tkinter' | Out-Null; $works = ($LASTEXITCODE -eq 0) }
    if (-not $works) {
        Write-Host 'Making a private space for its parts...'
        & $python -I -m venv --clear $venv
        if ($LASTEXITCODE -ne 0) { throw 'Could not set up Python for the scorecard.' }
    }
    Write-Host 'Downloading the parts it needs (about a minute)...'
    & $vpy -I -m pip install --disable-pip-version-check --quiet --only-binary :all: -r (Join-Path $source 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'A download failed. Check the internet connection and run Install.bat again.' }

    # Put the new copy in place in one move
    $new = Join-Path $InstallDir 'app-new'
    if (Test-Path $new) { Remove-Item $new -Recurse -Force }
    Copy-Item (Join-Path $source 'app') $new -Recurse
    Get-ChildItem $new -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
    if (Test-Path $app) { Remove-Item $app -Recurse -Force }
    Rename-Item $new 'app'
    Copy-Item (Join-Path $PSScriptRoot 'uninstall.ps1') $InstallDir -Force
    $version = ([regex]'VERSION = "([^"]+)"').Match((Get-Content (Join-Path $app 'scorecard\__init__.py') -Raw)).Groups[1].Value
    Set-Content (Join-Path $InstallDir 'installed.json') "{`"version`": `"$version`"}" -Encoding ASCII

    $pyw    = Join-Path $venv 'Scripts\pythonw.exe'
    $script = Join-Path $app 'main.py'
    if (-not $NoShortcuts) {
        $shell = New-Object -ComObject WScript.Shell
        $menu  = Join-Path ([Environment]::GetFolderPath('Programs')) $title
        New-Item -ItemType Directory -Force $menu | Out-Null
        $links = @(
            @((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Solar Scorecard for EG4.lnk'), $pyw, "-I `"$script`" launch", 'Update and open the report'),
            @((Join-Path $menu 'Solar Scorecard.lnk'), $pyw, "-I `"$script`" launch", 'Update and open the report'),
            @((Join-Path $menu 'Settings.lnk'), $pyw, "-I `"$script`" settings", 'Change the login, system, rates or cost'),
            @((Join-Path $menu 'Uninstall.lnk'), 'powershell.exe', "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'uninstall.ps1')`"", 'Remove Solar Scorecard'))
        foreach ($l in $links) {
            $s = $shell.CreateShortcut($l[0])
            $s.TargetPath = $l[1]; $s.Arguments = $l[2]; $s.Description = $l[3]
            $s.WorkingDirectory = $InstallDir
            $s.IconLocation = "$(Join-Path $app 'solar-scorecard.ico'),0"
            $s.Save()
        }
    }

    if (-not $NoTask -and (Confirm-Step 'Update by itself once a day? (EG4 deletes old 5-minute data, so this is worth having)')) {
        $esc  = { param($t) [Security.SecurityElement]::Escape($t) }
        $user = & $esc "$env:USERDOMAIN\$env:USERNAME"
        $at   = (Get-Date -Hour (Get-Random -Minimum 11 -Maximum 14) -Minute (Get-Random -Maximum 60) -Second 0).ToString('s')
        $xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Downloads new solar data from EG4 and rebuilds the Solar Scorecard. Read-only: it changes nothing on the inverter.</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>$user</UserId><Delay>PT3M</Delay></LogonTrigger>
    <CalendarTrigger><StartBoundary>$at</StartBoundary><Enabled>true</Enabled><ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>
  </Triggers>
  <Principals><Principal id="Author"><UserId>$user</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <ExecutionTimeLimit>PT2H</ExecutionTimeLimit>
    <Hidden>true</Hidden>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author"><Exec><Command>$(& $esc $pyw)</Command><Arguments>$(& $esc "-I `"$script`" task")</Arguments><WorkingDirectory>$(& $esc $InstallDir)</WorkingDirectory></Exec></Actions>
</Task>
"@
        try { Register-ScheduledTask -TaskName $taskName -Xml $xml -Force | Out-Null }
        catch { Write-Host "Windows did not allow the daily update ($($_.Exception.Message.Trim())). Everything else works; the icon still updates it." }
    }

    Write-Host ''
    Write-Host "Installed version $version. Open it any time with the Solar Scorecard for EG4 icon on your desktop."
    if (-not $NoLaunch) { Start-Process $pyw -ArgumentList "-I `"$script`" launch" -WorkingDirectory $InstallDir }
    exit 0
}
catch {
    Write-Host ''
    Write-Host "Stopped: $($_.Exception.Message)" -ForegroundColor Yellow
    exit 1
}
