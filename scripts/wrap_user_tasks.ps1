# =====================================================================
#  wrap_user_tasks.ps1 - wrap user-registered scheduled tasks through
#  hidden.vbs so a logon trigger does not flash a black console window.
#
#  Problem (observed on classroom PCs): a user-created task that runs
#    powershell.exe -File "D:\Tools\AutoDriveBackup.ps1" ...
#  without -WindowStyle Hidden opens a visible PowerShell window on
#  every logon. Our own scheduled tasks all go through wscript.exe
#  hidden.vbs, so they never do this.
#
#  This script finds any task in the -Allowlist that is NOT yet wrapped,
#  copies hidden.vbs next to the referenced .ps1 (same folder, whatever
#  drive it lives on: D:\Tools, C:\Tools, ...), and re-registers the
#  task with the action pointing at wscript.exe hidden.vbs.
#
#  Design notes used in the proven interactive fix on hum-2f-1121:
#  - Set-ScheduledTask -Action triggers an internal SID lookup on the
#    stored UserId; on Korean Windows + SSH context that fails with
#    ERROR_NONE_MAPPED (0x80070534). Export-ScheduledTask + text-regex
#    patching + Register-ScheduledTask -Xml avoids that.
#  - Strip the computer-name prefix from <UserId> (e.g. 'MACHINE\user'
#    -> 'user') so SSH-launched runs can re-register.
#  - Pass -User (Split-Path -Leaf $env:USERPROFILE) explicitly.
#  - PowerShell -match does not take Singleline; use .Contains for the
#    "has existing <Arguments>?" check.
#
#  Idempotent. Silent on no-op (exit 0, no output). ASCII only.
# =====================================================================
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$VbsSource,
    [string[]]$Allowlist = @('AutoDriveBackup'),
    [switch]$Verbose
)
$ErrorActionPreference = 'Stop'

function Note($m) { if ($Verbose) { Write-Output $m } }
function Say($m)  { Write-Output $m }

function Split-Args([string]$s) {
    $parts = @(); $buf = ''; $inq = $false
    foreach ($ch in $s.ToCharArray()) {
        if ($ch -eq '"') { $inq = -not $inq; $buf += $ch; continue }
        if ($ch -eq ' ' -and -not $inq) {
            if ($buf.Length -gt 0) { $parts += $buf; $buf = '' }
            continue
        }
        $buf += $ch
    }
    if ($buf.Length -gt 0) { $parts += $buf }
    return $parts
}

function Find-ScriptDir([string]$argLine) {
    # Pick the first .ps1 / .bat / .cmd path in the argument string. Used to drop
    # hidden.vbs in the same folder for self-containment. (Python scripts are not
    # wrapped this way: our rule is to go through _find_python.bat instead.)
    foreach ($tok in Split-Args $argLine) {
        $clean = $tok.Trim('"')
        $ext = [IO.Path]::GetExtension($clean).ToLower()
        if (@('.ps1', '.bat', '.cmd') -contains $ext -and (Test-Path $clean -PathType Leaf)) {
            return (Split-Path -Parent $clean)
        }
    }
    return $null
}

function Wrap-Task([string]$name) {
    $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($null -eq $t) { Note "  $name - not registered, skip"; return $null }
    $act = $t.Actions | Select-Object -First 1
    if ($null -eq $act) { Note "  $name - no action, skip"; return $null }
    $exe  = $act.Execute
    $argL = $act.Arguments

    if ($exe -ieq 'wscript.exe' -and $argL -like '*hidden.vbs*') {
        Note "  $name - already wrapped"
        return $null
    }
    # Only wrap known windowed hosts. Anything else, leave alone.
    if ($exe -inotmatch 'powershell\.exe$|pwsh\.exe$|cmd\.exe$') {
        Note "  $name - not a windowed host ($exe), skip"
        return $null
    }

    $dir = Find-ScriptDir $argL
    if ($null -eq $dir) { Note "  $name - no .ps1/.bat/.cmd/.py arg found, skip"; return $null }
    $vbsDest = Join-Path $dir 'hidden.vbs'
    Copy-Item -Force $VbsSource $vbsDest

    # New Arguments: "<vbs>" "<exe>" "<arg1>" "<arg2>" ...
    $orig = Split-Args $argL | ForEach-Object {
        if ($_ -match '^"(.*)"$') { $matches[1] } else { $_ }
    }
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('"' + $vbsDest + '" "' + $exe + '"')
    foreach ($a in $orig) { [void]$sb.Append(' "' + $a + '"') }
    $newArgs = $sb.ToString()

    # Patch task XML by text (XmlDocument round-trip triggered Principal
    # re-lookup on Korean Windows + SSH; this is reliable).
    $xmlText = Export-ScheduledTask -TaskName $name
    $xmlText = [regex]::Replace($xmlText, '<UserId>([^<]+?)\\([^<]+)</UserId>',
        { param($m) '<UserId>' + $m.Groups[2].Value + '</UserId>' })
    $xmlText = [regex]::Replace($xmlText,
        '(<Exec[^>]*>.*?<Command>)[^<]*(</Command>)',
        "`${1}wscript.exe`${2}",
        [System.Text.RegularExpressions.RegexOptions]::Singleline)
    $escArgs = [System.Security.SecurityElement]::Escape($newArgs)
    if ($xmlText.Contains('<Arguments>')) {
        $xmlText = [regex]::Replace($xmlText,
            '(<Exec[^>]*>.*?<Arguments>)[^<]*(</Arguments>)',
            "`${1}$escArgs`${2}",
            [System.Text.RegularExpressions.RegexOptions]::Singleline)
    } else {
        $xmlText = [regex]::Replace($xmlText,
            '(<Exec[^>]*>.*?<Command>[^<]*</Command>)',
            "`${1}<Arguments>$escArgs</Arguments>",
            [System.Text.RegularExpressions.RegexOptions]::Singleline)
    }

    $user = Split-Path -Leaf $env:USERPROFILE
    Register-ScheduledTask -TaskName $name -Xml $xmlText -User $user -Force | Out-Null
    Say "wrapped: $name (vbs -> $vbsDest)"
    return $name
}

$wrapped = @()
foreach ($n in $Allowlist) {
    $r = Wrap-Task $n
    if ($r) { $wrapped += $r }
}
# Silent on no-op; emit one summary line if anything changed (doctor picks this up).
if ($wrapped.Count -gt 0) {
    Say ("wrapped count: " + $wrapped.Count)
}
exit 0
