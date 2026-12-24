<#
Builds iyiCAM and puts it in its place without questions; ihub (https://github.com/ac2f/ihub, ihub.toml) runs it.

  ihub_windows.ps1              builds (build_windows.bat, with its self test) and replaces %USERPROFILE%\Desktop\iyiCAM
  ihub_windows.ps1 -SkipBuild   puts the finished dist\iyiCAM in place without building it again
  ihub_windows.ps1 -Uninstall   removes that folder; the settings (%USERPROFILE%\.iyicam) are kept

The program in use is touched only after the new one was built and has passed its test. If the service "iyiCAM-Agent" runs
from that folder it is stopped for the exchange and started again (administrator rights); if the new program does not
start, the old one is put back. An open iyiCAM is never closed: there may be a drawing in it that is not saved.
#>
param([switch]$SkipBuild, [switch]$Uninstall)

$ErrorActionPreference = 'Stop'
$root    = Split-Path -Parent $PSScriptRoot
$built   = Join-Path $root 'dist\iyiCAM'
$target  = Join-Path $env:USERPROFILE 'Desktop\iyiCAM'
$new     = "$target.new"
$old     = "$target.old"
$name    = 'iyiCAM-Agent'
$service = $null

function Stop-With([string]$text) { Write-Host "[X] $text"; exit 1 }

# (a trial of ihub in a temporary folder must not see the real service and the real windows)
if (-not $env:IHUB_YALITILMIS) {
    $s = Get-CimInstance Win32_Service -Filter "Name='$name'"
    if ($s -and $s.PathName.Replace('"', '').StartsWith("$target\", [StringComparison]::OrdinalIgnoreCase)) { $service = $s }
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($service -and -not $admin) { Stop-With "The service $name runs from $target; administrator rights are needed to replace it." }
}
# (a program that has just ended, or the virus scanner, can hold the folder for a moment)
function Move-Folder([string]$from, [string]$to) {
    for ($i = 1; ; $i++) {
        try { Rename-Item $from $to -ErrorAction Stop; return }
        catch { if ($i -ge 30) { throw }; Start-Sleep -Milliseconds 500 }
    }
}
function Assert-Closed {
    $open = Get-Process -Name 'iyiCAM' -ErrorAction SilentlyContinue |
        Where-Object { -not $_.Path -or $_.Path.StartsWith("$target\", [StringComparison]::OrdinalIgnoreCase) }
    if ($open -and -not $env:IHUB_YALITILMIS) { Stop-With 'iyiCAM is open. Save your work, close it and try again.' }
}
Assert-Closed

if ($Uninstall) {
    if ($service) { Stop-With "The service $name uses this folder. Remove it first: iyiCAM > Edit > Server and Agent." }
    foreach ($d in @($target, $new, $old)) { if (Test-Path $d) { Remove-Item -Recurse -Force $d } }
    Write-Host "Removed: $target (the settings were kept)"
    exit 0
}

if (-not $SkipBuild) {
    $ErrorActionPreference = 'Continue'           # (pip and PyInstaller write their messages to stderr)
    & cmd.exe /c "`"$PSScriptRoot\build_windows.bat`" --no-zip 2>&1" | ForEach-Object { Write-Host $_ }
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if ($code -ne 0) { Stop-With "The build failed (exit code $code); the installed program was not touched." }
}
if (-not (Test-Path (Join-Path $built 'iyicam-cli.exe'))) { Stop-With "There is no finished program in $built." }

# the copy is complete before anything in use is touched
if ((Test-Path $old) -and -not (Test-Path $target)) { Move-Folder $old $target }      # (an exchange that was cut off)
foreach ($d in @($new, $old)) { if (Test-Path $d) { Remove-Item -Recurse -Force $d } }
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
Copy-Item -Recurse $built $new
Assert-Closed

$running = $service -and (Get-Service $name).Status -ne 'Stopped'
if ($running) {
    Stop-Service $name
    (Get-Service $name).WaitForStatus('Stopped', [TimeSpan]::FromSeconds(30))
    # (the service is "stopped" a little before its process has ended)
    if ($service.ProcessId) { Wait-Process -Id $service.ProcessId -Timeout 30 -ErrorAction SilentlyContinue }
}
try {
    if (Test-Path $target) { Move-Folder $target $old }
    Move-Folder $new $target
    if ($running) { Start-Service $name; (Get-Service $name).WaitForStatus('Running', [TimeSpan]::FromSeconds(30)) }
} catch {
    $why = $_.Exception.Message
    if (Test-Path $old) {
        if ($running) { Stop-Service $name -ErrorAction SilentlyContinue }
        if (Test-Path $target) { Remove-Item -Recurse -Force $target }
        Move-Folder $old $target
    }
    if ($running) { Start-Service $name -ErrorAction SilentlyContinue }
    Stop-With "The program could not be replaced, the old one is back: $why"
}
if (Test-Path $old) { Remove-Item -Recurse -Force $old -ErrorAction SilentlyContinue }
Write-Host "Installed: $target"
exit 0
