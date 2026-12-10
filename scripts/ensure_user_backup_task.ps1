# =====================================================================
#  ensure_user_backup_task.ps1
#  Silently ensure the 'AutoDriveBackup' scheduled task is registered.
#
#  1) If the scheduled task is already registered -> silent no-op.
#  2) Else scan for an existing pair (Register-AutoBackupTask.ps1 +
#     AutoDriveBackup.ps1, legacy name ResticDriveBackup.ps1 also
#     accepted) anywhere on disk (common tool folders + user profile).
#  3) Else *deploy* the pair from the repo templates to C:\Tools and
#     attempt to register. The default layout targets a single-disk
#     PC: scripts in C:\Tools, backups in C:\DriveBackup.
#  4) If this PC looks like it has extra partitions or additional
#     physical disks (more than one fixed disk, or a non-system fixed
#     partition larger than 128 GB), log a reviewer note next to the
#     deployed scripts so the operator can later switch BackupRoot
#     and the install location to .\Tools on the larger drive.
#
#  Idempotent. Silent on no-op. ASCII only. Never fails doctor.
#
#  Return (first line on stdout) on action taken:
#    registered: <path>              existing pair found and registered
#    deployed+registered: <path>     templates deployed and task registered
#    deployed: <path>                templates deployed but need admin to register
#    needs-admin: <path>             pair found but not elevated
#    not-found                       cannot deploy and no pair found
#  No output when the task is already registered.
# =====================================================================
[CmdletBinding()]
param(
    [string]$TaskName = 'AutoDriveBackup',
    [string[]]$ScanRoots = @(),
    [string]$TemplateDir = (Join-Path $PSScriptRoot 'user_backup_templates'),
    [string]$DeployDir   = 'C:\Tools'
)
$ErrorActionPreference = 'SilentlyContinue'

function Is-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal $id).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

# ---- (1) already registered? silent exit. ----------------------------
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) { exit 0 }

# ---- (2) scan for an existing pair on disk --------------------------
function Find-Pair {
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
        $script:ScanRoots = $roots.ToArray()
    }
    foreach ($dir in ($ScanRoots | Sort-Object)) {
        $hit = Get-ChildItem -LiteralPath $dir -Filter 'Register-AutoBackupTask.ps1' `
                             -Recurse -Depth 3 -File -ErrorAction SilentlyContinue |
               Select-Object -First 1
        if (-not $hit) { continue }
        foreach ($name in @('AutoDriveBackup.ps1','ResticDriveBackup.ps1')) {
            $pair = Join-Path $hit.Directory.FullName $name
            if (Test-Path -LiteralPath $pair -PathType Leaf) { return $hit.FullName }
        }
    }
    return $null
}
$regScript = Find-Pair

# ---- (3) if no pair found, deploy templates to C:\Tools -------------
function Count-FixedDisks {
    # Detect multi-partition / extra HDD/SSD. Two signals, either alone enough:
    #   a) more than one Win32_DiskDrive (physical).
    #   b) any fixed logical disk (DriveType=3) other than system that is >128 GB.
    try {
        $drives = @(Get-CimInstance Win32_DiskDrive -ErrorAction Stop)
    } catch { $drives = @() }
    if ($drives.Count -gt 1) { return $true }
    $sysLetter = ($env:SystemDrive).TrimEnd(':').ToUpper()
    foreach ($d in (Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' -ErrorAction SilentlyContinue)) {
        $L = $d.DeviceID.TrimEnd(':').ToUpper()
        if ($L -ne $sysLetter -and $d.Size -gt 128GB) { return $true }
    }
    return $false
}

function Deploy-Templates {
    $src1 = Join-Path $TemplateDir 'AutoDriveBackup.ps1'
    $src2 = Join-Path $TemplateDir 'Register-AutoBackupTask.ps1'
    if (-not (Test-Path $src1) -or -not (Test-Path $src2)) { return $null }
    New-Item -ItemType Directory -Force -Path $DeployDir | Out-Null
    # Copy-Item is byte-exact; BOM of the template is preserved. Do NOT read/write
    # through PowerShell string cmdlets (Get-Content/Set-Content would lose BOM).
    Copy-Item -Force -LiteralPath $src1 -Destination (Join-Path $DeployDir 'AutoDriveBackup.ps1')
    Copy-Item -Force -LiteralPath $src2 -Destination (Join-Path $DeployDir 'Register-AutoBackupTask.ps1')
    # Reviewer note when the default C:\DriveBackup is probably not the right
    # answer (multi-disk/multi-partition PC). Human must pick the final location.
    # Note text is kept in a sibling template file (Korean + BOM) so this script
    # stays ASCII-only, which tests/test_scripts pins.
    if (Count-FixedDisks) {
        $noteSrc = Join-Path $TemplateDir 'REVIEW_REQUIRED.txt'
        if (Test-Path $noteSrc) {
            Copy-Item -Force -LiteralPath $noteSrc -Destination (Join-Path $DeployDir 'REVIEW_REQUIRED.txt')
        }
    }
    return (Join-Path $DeployDir 'Register-AutoBackupTask.ps1')
}

$deployed = $false
if (-not $regScript) {
    $regScript = Deploy-Templates
    if (-not $regScript) { Write-Output 'not-found'; exit 0 }
    $deployed = $true
}

# ---- (4) elevation-gated register. Silent (no UAC prompt). ----------
if (-not (Is-Admin)) {
    if ($deployed) { Write-Output ('deployed: ' + $regScript) }
    else { Write-Output ('needs-admin: ' + $regScript) }
    exit 0
}

# Syntax-check the pair before handing to the scheduler. If a file is broken
# (BOM lost by Notepad save, zero bytes, encoding damage), heal by backing up the
# broken copy next to it (<file>.broken-<ts>) and replacing it byte-exact from the
# repo template. Re-check afterwards. User-side edits (BackupRoot etc.) are
# preserved in the .broken-<ts> file - caller can diff and re-apply.
function Parse-Clean([string]$path) {
    $perr = $null
    [System.Management.Automation.Language.Parser]::ParseFile($path, [ref]$null, [ref]$perr) | Out-Null
    return [bool](-not $perr)
}

function Heal-Broken([string]$dir) {
    $healed = @()
    $t1 = Join-Path $TemplateDir 'AutoDriveBackup.ps1'
    $t2 = Join-Path $TemplateDir 'Register-AutoBackupTask.ps1'
    if (-not (Test-Path $t1) -or -not (Test-Path $t2)) { return $healed }
    $ts = Get-Date -Format 'yyyyMMdd-HHmmss'
    $pairs = @(
        @{ file = 'AutoDriveBackup.ps1';         src = $t1 },
        @{ file = 'ResticDriveBackup.ps1';       src = $t1 },        # legacy name - same template
        @{ file = 'Register-AutoBackupTask.ps1'; src = $t2 }
    )
    foreach ($entry in $pairs) {
        $dst = Join-Path $dir $entry.file
        if (-not (Test-Path $dst)) { continue }
        if (Parse-Clean $dst) { continue }
        $bak = "$dst.broken-$ts"
        Move-Item -LiteralPath $dst -Destination $bak -Force
        Copy-Item -Force -LiteralPath $entry.src -Destination $dst
        $healed += $dst
    }
    return $healed
}

$dir = Split-Path -Parent $regScript
$broken = @()
foreach ($f in @('AutoDriveBackup.ps1', 'ResticDriveBackup.ps1', 'Register-AutoBackupTask.ps1')) {
    $p = Join-Path $dir $f
    if ((Test-Path $p) -and -not (Parse-Clean $p)) { $broken += $p }
}
$healed = @()
if ($broken.Count -gt 0) {
    $healed = @(Heal-Broken $dir)
    # Re-verify after heal.
    foreach ($f in @('AutoDriveBackup.ps1', 'ResticDriveBackup.ps1', 'Register-AutoBackupTask.ps1')) {
        $p = Join-Path $dir $f
        if ((Test-Path $p) -and -not (Parse-Clean $p)) {
            # Heal did not cover this file (name not in template map, or template itself bad).
            Write-Output ('syntax-error: ' + $p)
            exit 0
        }
    }
}

$pwsh = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$p = Start-Process -FilePath $pwsh `
    -ArgumentList @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                    '-File', $regScript) `
    -WindowStyle Hidden -Wait -PassThru
if ($p.ExitCode -eq 0) {
    $prefix = ''
    if ($healed.Count -gt 0) { $prefix = 'healed+' }
    if ($deployed) { Write-Output ($prefix + 'deployed+registered: ' + $regScript) }
    else           { Write-Output ($prefix + 'registered: ' + $regScript) }
    exit 0
}
Write-Output ('register-failed(exit ' + $p.ExitCode + '): ' + $regScript)
exit 0
