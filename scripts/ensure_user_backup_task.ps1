# =====================================================================
#  ensure_user_backup_task.ps1
#  Silently ensure the 'ResticDriveBackup' scheduled task is registered.
#
#  Finds the pair (Register-AutoBackupTask.ps1 + ResticDriveBackup.ps1)
#  wherever it lives on disk (D:\Tools, C:\Tools, user Desktop, ...),
#  then runs Register-AutoBackupTask.ps1 if the scheduled task is not
#  already present.
#
#  Idempotent. Silent on no-op. ASCII only.
#
#  Return (stdout, one line) on action taken:
#    registered: <path to Register-AutoBackupTask.ps1>
#    needs-admin: <path>              (found pair, but not elevated)
#    not-found                         (no pair on disk; nothing to do)
#  No output when the task is already registered.
# =====================================================================
[CmdletBinding()]
param(
    [string]$TaskName = 'ResticDriveBackup',
    [string[]]$ScanRoots = @()         # optional override; defaults = well-known places
)
$ErrorActionPreference = 'SilentlyContinue'

function Is-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal $id).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

# 1) Already registered? -> silent exit 0.
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    exit 0
}

# 2) Build the scan list. Common tool folders on fixed/removable drives + the
#    user's typical script stashes. Keep it bounded; this runs inside doctor.
if (-not $ScanRoots -or $ScanRoots.Count -eq 0) {
    $roots = New-Object System.Collections.Generic.List[string]
    foreach ($d in (Get-PSDrive -PSProvider FileSystem -ErrorAction SilentlyContinue)) {
        foreach ($sub in @('Tools', 'Scripts', 'Automation', 'Backup', 'DriveBackup')) {
            $p = Join-Path ($d.Root) $sub
            if (Test-Path $p -PathType Container) { $roots.Add($p) }
        }
    }
    foreach ($p in @("$env:USERPROFILE\Documents", "$env:USERPROFILE\Desktop")) {
        if (Test-Path $p -PathType Container) { $roots.Add($p) }
    }
    $ScanRoots = $roots.ToArray()
}

# 3) Find Register-AutoBackupTask.ps1 that has its ResticDriveBackup.ps1 pair
#    in the same folder. First match wins (stable order via -Path sorting).
$regScript = $null
foreach ($dir in ($ScanRoots | Sort-Object)) {
    $hit = Get-ChildItem -LiteralPath $dir -Filter 'Register-AutoBackupTask.ps1' `
                         -Recurse -Depth 3 -File -ErrorAction SilentlyContinue |
           Select-Object -First 1
    if (-not $hit) { continue }
    $pair = Join-Path $hit.Directory.FullName 'ResticDriveBackup.ps1'
    if (Test-Path -LiteralPath $pair -PathType Leaf) {
        $regScript = $hit.FullName
        break
    }
}
if (-not $regScript) {
    Write-Output 'not-found'
    exit 0
}

# 4) Need admin to Register-ScheduledTask with -RunLevel Highest. If not elevated,
#    just report so doctor can hint - do NOT prompt UAC (silent requirement).
if (-not (Is-Admin)) {
    Write-Output ('needs-admin: ' + $regScript)
    exit 0
}

# 5) Run Register-AutoBackupTask.ps1. -NonInteractive so it cannot hang on prompts.
$pwsh = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$p = Start-Process -FilePath $pwsh `
    -ArgumentList @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                    '-File', $regScript) `
    -WindowStyle Hidden -Wait -PassThru
if ($p.ExitCode -eq 0) {
    Write-Output ('registered: ' + $regScript)
    exit 0
}
Write-Output ('register-failed(exit ' + $p.ExitCode + '): ' + $regScript)
exit 0           # Never fail doctor; just report.
