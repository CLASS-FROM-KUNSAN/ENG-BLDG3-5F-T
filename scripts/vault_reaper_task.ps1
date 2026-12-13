# Register (or remove / run) the SYSTEM task that kills orphaned VeraCrypt processes.
#
# Why (measured 2026-12-14): VeraCrypt Format shows a modal error dialog even with /silent
# (e.g. "container file size ... greater than the available disk free space") and waits for OK.
# vault._run kills it through its own process handle, but if the parent died first (crash,
# killed session) the orphan stays forever: VeraCrypt 1.26 memory protection denies other
# processes of the same user (Stop-Process / taskkill /F -> "Access is denied"). SYSTEM has
# SeDebugPrivilege, which overrides that DACL.
#
# Safety:
#   - No script FILE runs as SYSTEM. The logic is embedded in the task (-EncodedCommand), so a
#     normal user cannot change what SYSTEM runs by editing the repo (user-writable).
#   - Task security: SYSTEM + Administrators full; Authenticated Users read + RUN only. So the
#     guard (normal user) can start it on demand (schtasks /run), but cannot change it.
#   - Kills ONLY "VeraCrypt Format.exe" / "VeraCrypt.exe" whose command line has /silent (our
#     unattended calls -- never a VeraCrypt the user opened) AND whose parent is gone or that
#     ran > 20 min (create timeout is 15). Never logs the command line (it holds the password).
#
# Usage (needs admin; self-elevates):
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\vault_reaper_task.ps1
#   ... -Remove      unregister
#   ... -RunNow      just start it (no admin needed)

param([switch]$Remove, [switch]$RunNow, [switch]$NoElevate)

$ErrorActionPreference = "Stop"
$Folder = "\Sync Note"
$Name = "VaultReaper"
$Full = "$Folder\$Name"

if ($RunNow) {
    & schtasks.exe /run /tn $Full | Out-Null
    exit $LASTEXITCODE
}

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$admin = ([Security.Principal.WindowsPrincipal]$id).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    if ($NoElevate) { Write-Host "Administrator rights are needed to register $Full."; exit 1 }
    $argv = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-NoElevate")
    if ($Remove) { $argv += "-Remove" }
    try {
        $p = Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -ArgumentList $argv -Wait -PassThru
    } catch { Write-Host "UAC was declined: $($_.Exception.Message)"; exit 1 }
    exit $p.ExitCode
}

$svc = New-Object -ComObject Schedule.Service
$svc.Connect()
try { $folderObj = $svc.GetFolder($Folder) } catch { $folderObj = $svc.GetFolder("\").CreateFolder($Folder) }

if ($Remove) {
    try { $folderObj.DeleteTask($Name, 0); Write-Host "Removed $Full" } catch { Write-Host "$Full not registered" }
    exit 0
}

# ---- what SYSTEM runs (embedded; ASCII only) ------------------------------------------------
$reaper = @'
$ErrorActionPreference = "SilentlyContinue"
$dir = Join-Path $env:ProgramData "sync-note"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$log = Join-Path $dir "vault_reaper.log"
$now = Get-Date
$lines = @()
$procs = Get-CimInstance Win32_Process -Filter "Name='VeraCrypt Format.exe' OR Name='VeraCrypt.exe'"
foreach ($p in $procs) {
    $cl = [string]$p.CommandLine
    if ($cl -notmatch '(?i)(^|\s)/silent(\s|$)') { continue }
    $parent = Get-CimInstance Win32_Process -Filter ("ProcessId=" + $p.ParentProcessId)
    $parentAlive = [bool]($parent -and $parent.CreationDate -le $p.CreationDate)
    $age = [math]::Round(($now - $p.CreationDate).TotalMinutes, 1)
    if ($parentAlive -and $age -lt 20) { continue }
    $ok = $true
    try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop } catch { $ok = $false }
    $lines += ("{0:yyyy-MM-dd HH:mm:ss} killed={1} pid={2} name={3} parent_alive={4} age_min={5}" -f `
               $now, $ok, $p.ProcessId, $p.Name, $parentAlive, $age)
}
if ($lines.Count) {
    $old = @(); if (Test-Path $log) { $old = @(Get-Content $log -Tail 300) }
    Set-Content -Path $log -Value ($old + $lines) -Encoding ASCII
}
'@
$enc = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($reaper))

$def = $svc.NewTask(0)
$def.RegistrationInfo.Description = "Sync Note: kill orphaned VeraCrypt processes stuck on an error dialog (only /silent runs started by Sync Note whose parent is gone or that ran > 20 min). Runs as SYSTEM because VeraCrypt memory protection blocks normal users."
$def.Principal.UserId = "S-1-5-18"
$def.Principal.LogonType = 5            # TASK_LOGON_SERVICE_ACCOUNT
$def.Principal.RunLevel = 1             # highest
$s = $def.Settings
$s.MultipleInstances = 2                # ignore new
$s.ExecutionTimeLimit = "PT5M"
$s.StartWhenAvailable = $true
$s.DisallowStartIfOnBatteries = $false
$s.StopIfGoingOnBatteries = $false
$s.Hidden = $true
$t = $def.Triggers.Create(1)            # time trigger, repeat every 10 min forever
$t.StartBoundary = (Get-Date).ToString("yyyy-MM-dd'T'HH:mm:ss")
$t.Repetition.Interval = "PT10M"
$t.Repetition.Duration = ""
$def.Triggers.Create(8) | Out-Null      # at boot
$a = $def.Actions.Create(0)
$a.Path = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$a.Arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -EncodedCommand $enc"

# SYSTEM, Administrators: full. Authenticated Users: read + run (on demand), no write.
$sddl = "D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;GRGX;;;AU)"
$folderObj.RegisterTaskDefinition($Name, $def, 6, "S-1-5-18", $null, 5, $sddl) | Out-Null
Write-Host "Registered $Full (SYSTEM)."
exit 0
