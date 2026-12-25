<#
.SYNOPSIS
    janitarr installer for Windows (Task Scheduler).

.DESCRIPTION
    Downloads the janitarr python runner and the arr helper into the arr config
    folder, then registers a Task Scheduler task that runs the runner every few
    minutes. Run from an Administrator PowerShell.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\janitarr.ps1 -ConfigDir "C:\ProgramData\Radarr"
#>
param(
    [string]$ConfigDir = "",
    [ValidateSet("radarr", "sonarr", "")][string]$App = "",
    [string]$Repo = "https://raw.githubusercontent.com/kftar/janitarr/main",
    [int]$IntervalMinutes = 15
)

$ErrorActionPreference = "Stop"

function Write-Log([string]$Message) { Write-Host "[janitarr] $Message" }

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    throw "Run this script as Administrator (it creates a scheduled task)."
}

if (-not $ConfigDir) {
    foreach ($candidate in @("$env:ProgramData\Radarr", "$env:ProgramData\Sonarr")) {
        if (Test-Path (Join-Path $candidate "config.xml")) { $ConfigDir = $candidate; break }
    }
}
if (-not $ConfigDir -or -not (Test-Path $ConfigDir)) {
    throw "ConfigDir not found. Pass -ConfigDir 'C:\ProgramData\Radarr'."
}
$ConfigDir = (Resolve-Path $ConfigDir).Path

function Download([string]$Relative, [string]$Dest) {
    $tmp = "$Dest.janitarr-tmp"
    New-Item -ItemType Directory -Force -Path (Split-Path $Dest -Parent) | Out-Null
    Invoke-WebRequest -UseBasicParsing -Uri "$Repo/$Relative" -OutFile $tmp
    Move-Item -Force $tmp $Dest
    Write-Log "updated $Dest"
}

if (-not $App) {
    if (Test-Path (Join-Path $ConfigDir "sonarr.db")) {
        $App = "sonarr"
    } elseif (Test-Path (Join-Path $ConfigDir "radarr.db")) {
        $App = "radarr"
    } else {
        $cfg = Join-Path $ConfigDir "config.xml"
        if (Test-Path $cfg) {
            [xml]$xml = Get-Content -Raw $cfg
            $inst = "" + $xml.Config.InstanceName
            if ($inst -match "(?i)sonarr") { $App = "sonarr" }
            elseif ($inst -match "(?i)radarr") { $App = "radarr" }
        }
    }
}
if (-not $App) { throw "Cannot detect Radarr/Sonarr in $ConfigDir." }
Write-Log "app=$App config=$ConfigDir"

$pyExe = $null
$pyArgs = @()
foreach ($candidate in @("py", "python", "python3")) {
    $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($cmd) {
        $pyExe = $cmd.Source
        if ($candidate -eq "py") { $pyArgs = @("-3") }
        break
    }
}
if (-not $pyExe) { throw "Python 3 is required. Install it from https://www.python.org/ and re-run." }

Download "janitarr.py" (Join-Path $ConfigDir "janitarr.py")
Download "$App/ImportBlockedCleaner.py" (Join-Path $ConfigDir "scripts\ImportBlockedCleaner.py")
$conf = Join-Path $ConfigDir "import-blocked-cleaner.conf"
if (-not (Test-Path $conf)) {
    Download "import-blocked-cleaner.conf" $conf
} else {
    Write-Log "keeping existing $conf"
}

$leaf = (Split-Path $ConfigDir -Leaf) -replace '[^A-Za-z0-9._-]', '-'
$taskName = "janitarr-" + $leaf.ToLower()
$runner = Join-Path $ConfigDir "janitarr.py"
$argList = (@($pyArgs) + @("`"$runner`"", "--config-dir", "`"$ConfigDir`"", "--once")) -join " "

$action = New-ScheduledTaskAction -Execute $pyExe -Argument $argList -WorkingDirectory $ConfigDir
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes) `
    -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "janitarr ImportBlockedCleaner ($ConfigDir)" -Force | Out-Null

Write-Log "registered scheduled task '$taskName' (every $IntervalMinutes min)"
Start-ScheduledTask -TaskName $taskName
Write-Log "done"
