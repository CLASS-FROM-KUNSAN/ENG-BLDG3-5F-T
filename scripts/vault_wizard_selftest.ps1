# Self-test of the wizard driver (vault_wizard_install.ps1) on the REAL VeraCrypt MSI UI -- changes nothing.
#
# Needs VeraCrypt ALREADY installed: the MSI then opens in maintenance mode, and this walks
#   Welcome(Next) -> maintenance page -> Cancel -> "Are you sure you want to cancel?" (popup)
#   -> UserExit page (Finish)
# with ANOTHER window in front the whole time (what a classroom PC did when someone clicked the
# console). It checks, with the driver's own functions (dot-sourced):
#   - Press() on Next/Finish takes effect without focus and is VERIFIED (page changed / msiexec exited)
#   - Decide() answers the cancel popup with "No" (never cancels) and skips the blocked wizard under it
#   - Decide() picks Finish on the last page
# Exit 0 = all passed. Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\vault_wizard_selftest.ps1 -Msi <path.msi>

param([Parameter(Mandatory = $true)][string]$Msi, [int]$StepDelayMs = 0)
$ErrorActionPreference = "Stop"
$TestMsi = (Resolve-Path -LiteralPath $Msi).Path        # dot-sourcing below resets $Msi (driver's param)
$Delay = $StepDelayMs
. (Join-Path $PSScriptRoot "vault_wizard_install.ps1") -Log (Join-Path ([IO.Path]::GetTempPath()) "syncnote_veracrypt_wizard_selftest.log")

$fail = 0
function Pause-Show([string]$what) { if ($Delay -gt 0) { Write-Host "  .. $what"; Start-Sleep -Milliseconds $Delay } }
function Raw-Press($el) {
    # TEST-ONLY press (Yes to reach the Finish page): the driver's Press refuses never-press names on purpose.
    $h = Hwnd $el
    [void]$Win32::PostMessage($Win32::GetParent($h), $WM_COMMAND, [IntPtr]$Win32::GetDlgCtrlID($h), $h)
    return "raw"
}
function Check([bool]$ok, [string]$what) {
    if ($ok) { Write-Host "  PASS $what" } else { Write-Host "  FAIL $what"; $script:fail++ }
}
function Wait-Win($proc, [string]$name, [int]$sec = 20) {
    $end = (Get-Date).AddSeconds($sec)
    while ((Get-Date) -lt $end) {
        foreach ($w in (Setup-Windows @($proc))) {
            $c = Controls $w
            if ($c.map.ContainsKey($name)) { return @{ win = $w; ctl = $c } }
        }
        Start-Sleep -Milliseconds 300
    }
    return $null
}
function Steal-Focus {
    $code = 'Add-Type -AssemblyName System.Windows.Forms; $f = New-Object Windows.Forms.Form; ' +
            '$f.Text = "focus-thief"; $f.Add_Shown({ $f.Activate() }); [Windows.Forms.Application]::Run($f)'
    $p = Start-Process powershell.exe -PassThru -ArgumentList @("-NoProfile", "-Command", $code)
    Start-Sleep -Seconds 3
    return $p
}

if (-not (Test-Path (Join-Path $env:ProgramFiles "VeraCrypt\VeraCrypt.exe"))) {
    Write-Host "VeraCrypt is not installed -- this self-test needs maintenance mode."; exit 2
}
$proc = Start-Process msiexec.exe -PassThru -ArgumentList @("/i", "`"$TestMsi`"")
$thief = Steal-Focus
try {
    $p1 = Wait-Win $proc "next"
    Check ($null -ne $p1) "maintenance welcome page found"
    $fg = $Win32::GetForegroundWindow()
    Check ($fg -ne $Win32::GetAncestor((Hwnd $p1.win), 2)) "setup window is NOT in front (focus stolen)"
    $d = Decide $p1.ctl @{}
    Check ($d.name -eq "next") "Decide -> next on welcome"
    Pause-Show "driver presses NEXT (setup window is in the background)"
    $how = Press $p1.ctl.map["next"] "next" $proc
    Check ($how -like "wm_command*") "Next pressed without focus via WM_COMMAND (got '$how')"

    $p2 = Wait-Win $proc "cancel"
    # test-only: open the popup with ONE WM_COMMAND (Press would retry: opening a popup does not make
    # the Cancel button disappear -- the driver itself never presses Cancel)
    Pause-Show "test only: press CANCEL to make the 'are you sure?' popup appear"
    $hc = Hwnd $p2.ctl.map["cancel"]
    [void]$Win32::PostMessage($Win32::GetParent($hc), $WM_COMMAND, [IntPtr]$Win32::GetDlgCtrlID($hc), $hc)
    Start-Sleep -Milliseconds 1500
    foreach ($w in (Setup-Windows @($proc))) {
        Write-Host ("    window '{0}' enabled={1} :: {2}" -f $w.Current.Name, $Win32::IsWindowEnabled((Hwnd $w)), (Controls $w).text)
    }
    $pop = $null; $blocked = 0
    $dlgs = @(Setup-Windows @($proc))
    Check ($dlgs.Count -ge 2) "popup is seen as its own dialog (nested in the wizard, innermost first)"
    foreach ($w in $dlgs) {
        $c = Controls $w
        $h = Hwnd $w
        if ($h -ne [IntPtr]::Zero -and -not $Win32::IsWindowEnabled($h)) { $blocked++ ; continue }
        if (-not $pop -and $c.map.ContainsKey("yes") -and $c.map.ContainsKey("no")) { $pop = @{ win = $w; ctl = $c } }
    }
    Check (-not $pop -or -not $pop.ctl.map.ContainsKey("next")) "popup's buttons are not mixed with the wizard's"
    Check ($null -ne $pop) "cancel confirmation popup found"
    Check ($blocked -ge 1) "wizard under the popup is disabled (driver skips it)"
    $d = Decide $pop.ctl @{}
    Check ($d.name -eq "no") "Decide -> NO on 'are you sure you want to cancel' (never cancels)"
    Pause-Show "driver presses NO on the cancel popup"
    $how = Press $pop.ctl.map["no"] "no" $proc                             # what the driver really does
    Check ($how -like "wm_command*") "NO pressed without focus, popup closed (via '$how')"

    Pause-Show "test only: open the popup again and press YES to reach the Finish page"
    $p2 = Wait-Win $proc "cancel"
    $hc = Hwnd $p2.ctl.map["cancel"]
    [void]$Win32::PostMessage($Win32::GetParent($hc), $WM_COMMAND, [IntPtr]$Win32::GetDlgCtrlID($hc), $hc)
    Start-Sleep -Milliseconds 1500
    $pop = $null
    foreach ($w in @(Setup-Windows @($proc))) { $c = Controls $w; if (-not $pop -and $c.map.ContainsKey("yes")) { $pop = @{ win = $w; ctl = $c } } }
    $how = Raw-Press $pop.ctl.map["yes"]                           # test-only: go to UserExit
    $p3 = Wait-Win $proc "finish"
    Check ($null -ne $p3) "Finish page reached"
    $d = Decide $p3.ctl @{}
    Check ($d.name -eq "finish") "Decide -> finish"
    Check ($Win32::GetForegroundWindow() -ne $Win32::GetAncestor((Hwnd $p3.win), 2)) "Finish page is NOT in front"
    Pause-Show "driver presses FINISH (setup window is in the background)"
    $how = Press $p3.ctl.map["finish"] "finish" $proc
    Check ([bool]$how -and $proc.WaitForExit(5000)) "Finish pressed without focus and msiexec EXITED (via '$how')"
} finally {
    if (-not $proc.HasExited) { $proc.Kill() }
    if (-not $thief.HasExited) { $thief.Kill() }
}
# --- part 2: the code-based fallback alone (no names at all) -- control ids measured on this MSI ------
$UidReady = ((Get-FileHash -LiteralPath $TestMsi -Algorithm SHA256).Hash.ToLower() -eq $UidTable.sha256)
Check $UidReady "control-id table matches this MSI (pinned SHA-256)"
$proc = Start-Process msiexec.exe -PassThru -ArgumentList @("/i", "`"$TestMsi`"")
$thief = Steal-Focus
try {
    $p1 = Wait-Win $proc "next"
    $dh = Hwnd $p1.win
    $u = Decide-ByUid $dh
    Check ($u.id -eq 2788) "by id: welcome page -> Next (2788), without reading any label"
    Pause-Show "fallback presses Next by control id 2788"
    $how = Act-ById $dh $u $proc
    Check ($how -like "wm_command*") "Next pressed by id (via '$how')"
    $p2 = Wait-Win $proc "cancel"
    Check ($null -eq (Decide-ByUid (Hwnd $p2.win))) "by id: maintenance page -> nothing (Repair/Change/Remove/Cancel are never pressed)"
    $hc = Hwnd $p2.ctl.map["cancel"]
    [void]$Win32::PostMessage($Win32::GetParent($hc), $WM_COMMAND, [IntPtr]$Win32::GetDlgCtrlID($hc), $hc)   # test-only: open popup
    Start-Sleep -Milliseconds 1500
    $popDlg = $null
    foreach ($w in @(Setup-Windows @($proc))) { $h = Hwnd $w; if ($Win32::IsWindowEnabled($h) -and (Decide-ByUid $h)) { $popDlg = $h; break } }
    $u = Decide-ByUid $popDlg
    Check ($u.id -eq 2792) "by id: cancel confirmation -> No (2792), never Yes (2793)"
    Pause-Show "fallback presses No by control id 2792"
    $how = Act-ById $popDlg $u $proc
    Check ($how -like "wm_command*") "No pressed by id (via '$how')"
    # test-only: to the Finish page
    $p2 = Wait-Win $proc "cancel"; $hc = Hwnd $p2.ctl.map["cancel"]
    [void]$Win32::PostMessage($Win32::GetParent($hc), $WM_COMMAND, [IntPtr]$Win32::GetDlgCtrlID($hc), $hc); Start-Sleep -Milliseconds 1500
    foreach ($w in @(Setup-Windows @($proc))) { $c = Controls $w; if ($c.map.ContainsKey("yes")) { [void](Raw-Press $c.map["yes"]); break } }
    $p3 = Wait-Win $proc "finish"
    $u = Decide-ByUid (Hwnd $p3.win)
    Check ($u.id -eq 2764) "by id: finish page -> Finish (2764)"
    Pause-Show "fallback presses Finish by control id 2764"
    $how = Act-ById (Hwnd $p3.win) $u $proc
    Check ([bool]$how -and $proc.WaitForExit(5000)) "Finish pressed by id and msiexec EXITED (via '$how')"
} finally {
    if (-not $proc.HasExited) { $proc.Kill() }
    if (-not $thief.HasExited) { $thief.Kill() }
}

# --- part 3: Finish fast path (cheap Win32 check every 25 ms instead of one UIA tick every 400 ms) ------
function To-Finish($proc) {
    $p2 = Wait-Win $proc "cancel"; $hc = Hwnd $p2.ctl.map["cancel"]
    [void]$Win32::PostMessage($Win32::GetParent($hc), $WM_COMMAND, [IntPtr]$Win32::GetDlgCtrlID($hc), $hc)
    Start-Sleep -Milliseconds 1500
    foreach ($w in @(Setup-Windows @($proc))) { $c = Controls $w; if ($c.map.ContainsKey("yes")) { $null = Raw-Press $c.map["yes"]; break } }
}
foreach ($mode in @("by id", "by label (id table off)")) {
    $UidReady = ($mode -eq "by id")
    $proc = Start-Process msiexec.exe -PassThru -ArgumentList @("/i", "`"$TestMsi`"")
    $thief = Steal-Focus
    try {
        $null = Wait-Win $proc "next"
        Check ((Find-FinishFast $proc) -eq [IntPtr]::Zero) "fast check: no Finish on the welcome page ($mode)"
        To-Finish $proc
        $sw = [Diagnostics.Stopwatch]::StartNew()
        $fh = [IntPtr]::Zero
        while ($fh -eq [IntPtr]::Zero -and $sw.ElapsedMilliseconds -lt 10000) { $fh = Find-FinishFast $proc; if ($fh -eq [IntPtr]::Zero) { Start-Sleep -Milliseconds 25 } }
        $found = $sw.ElapsedMilliseconds
        Check ($fh -ne [IntPtr]::Zero) "fast check found Finish ($mode)"
        $sw.Restart()
        $how = Press ($AE::FromHandle($fh)) "finish" $proc
        $gone = $proc.WaitForExit(3000)
        Check ($gone -and $how -like "wm_command*") ("Finish pressed {0} ms after found, msiexec exited {1} ms after that ({2}) [{3}]" -f 0, $sw.ElapsedMilliseconds, $how, $mode)
    } finally {
        if (-not $proc.HasExited) { $proc.Kill() }
        if (-not $thief.HasExited) { $thief.Kill() }
    }
}

# --- part 4: the fast Win32 pass for EVERY page (what the main loop runs every 25 ms) -----------------
function Until-Act($proc, [int]$sec = 10) {
    # Run the fast pass like the main loop does; return (result, ms until it acted).
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $sec * 1000) {
        $r = Fast-Pass @($proc) @{} $proc
        if ($r) { return @($r, $sw.ElapsedMilliseconds) }
        Start-Sleep -Milliseconds 25
    }
    return @("", $sw.ElapsedMilliseconds)
}
foreach ($mode in @("by label", "by control id only")) {
    $UidReady = $true
    $ForceUidFallback = ($mode -eq "by control id only")
    $proc = Start-Process msiexec.exe -PassThru -ArgumentList @("/i", "`"$TestMsi`"")
    $thief = Steal-Focus
    try {
        $r = Until-Act $proc 20
        Check ($r[0] -like "*next*wm_command*") ("[{0}] welcome page: Next pressed by the fast pass ({1}) -- {2} ms after the window was up" -f $mode, $r[0], $r[1])
        $sw = [Diagnostics.Stopwatch]::StartNew()
        $none = Fast-Pass @($proc) @{} $proc
        $null = Wait-Win $proc "cancel"
        $none = Fast-Pass @($proc) @{} $proc
        Check (-not $none) "[$mode] maintenance page: the fast pass presses nothing (default there is Repair)"
        $p2 = Wait-Win $proc "cancel"; $hc = Hwnd $p2.ctl.map["cancel"]                 # test-only: popup
        [void]$Win32::PostMessage($Win32::GetParent($hc), $WM_COMMAND, [IntPtr]$Win32::GetDlgCtrlID($hc), $hc)
        $r = Until-Act $proc 10
        Check ($r[0] -like "*no*wm_command*") ("[{0}] cancel popup: No pressed by the fast pass ({1}) -- {2} ms" -f $mode, $r[0], $r[1])
        To-Finish $proc
        $r = Until-Act $proc 10
        $gone = $proc.WaitForExit(3000)
        Check ($gone -and $r[0] -like "*finish*wm_command*") ("[{0}] finish page: Finish pressed by the fast pass ({1}) -- {2} ms, msiexec exited" -f $mode, $r[0], $r[1])
    } finally {
        if (-not $proc.HasExited) { $proc.Kill() }
        if (-not $thief.HasExited) { $thief.Kill() }
    }
}
$ForceUidFallback = $false

# --- part 5: the X button (WM_SYSCOMMAND SC_CLOSE) -> popup -> back to the installer ------------------
function X-Close([IntPtr]$h) { [void]$Win32::PostMessage($h, 0x0112, [IntPtr]0xF060, [IntPtr]::Zero) }
function Front-Page($proc) { @([SyncNote.Wiz]::TopWindows([uint32]$proc.Id) | Where-Object { $Win32::IsWindowEnabled($_) })[0] }
function Page-Text($proc) { $t = Front-Page $proc; if ($t) { (Controls-Win32 $t).text } else { "" } }
function Wait-Popup-Up($proc, [int]$sec = 8) {
    # the X message is posted: wait until the cancel popup is really up (enabled, with Yes/No)
    $end = (Get-Date).AddSeconds($sec)
    while ((Get-Date) -lt $end) {
        $t = Front-Page $proc
        if ($t) { $c = Controls-Win32 $t; if ($c.map.ContainsKey("no") -and $c.map.ContainsKey("yes")) { return $true } }
        Start-Sleep -Milliseconds 25
    }
    return $false
}
$UidReady = $true
$proc = Start-Process msiexec.exe -PassThru -ArgumentList @("/i", "`"$TestMsi`"")
$thief = Steal-Focus
try {
    $null = Wait-Win $proc "next"
    foreach ($page in @("maintenance welcome", "maintenance type")) {
        $before = Page-Text $proc
        X-Close (Front-Page $proc)
        Check (Wait-Popup-Up $proc) "[$page] X -> the cancel popup appears"
        $r = Until-Act $proc 10
        Start-Sleep -Milliseconds 300
        Check ($r[0] -like "*no*wm_command*" -and (Page-Text $proc) -eq $before -and -not $proc.HasExited) `
              "[$page] X -> cancel popup -> driver pressed No ($($r[0])) -> back on the same page"
        X-Close (Front-Page $proc)
        $null = Wait-Popup-Up $proc
        X-Close (Front-Page $proc)                                   # X on the popup itself
        Start-Sleep -Milliseconds 800
        Check ((Page-Text $proc) -eq $before -and -not $proc.HasExited) "[$page] X on the popup itself -> back on the same page"
        if ($page -eq "maintenance welcome") { $null = Press ($Win32::GetDlgItem((Front-Page $proc), 2788)) "next" $proc; Start-Sleep 1 }
    }
    Check ($NeverPress -contains "return" -and $NeverPress -contains "exit") "never-press list has Return/Exit (X traps)"
    Check ((Press ($Win32::GetDlgItem((Front-Page $proc), 2726)) "cancel" $proc) -eq "") "Press refuses a never-press name (cancel)"
} finally {
    if (-not $proc.HasExited) { $proc.Kill() }
    if (-not $thief.HasExited) { $thief.Kill() }
}

# --- part 6: STUCK -> screenshots + window text -> setup closed -> exit 5 (user and hidden desktop) -------
# The maintenance page has nothing safe to press, so the real driver (main flow) declares it stuck.
foreach ($mode in @("user desktop", "hidden desktop")) {
    $dir = Join-Path ([IO.Path]::GetTempPath()) ("vc-selftest-stuck-" + [Guid]::NewGuid().ToString("N"))
    $logf = "$dir.log"
    $argv = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$(Join-Path $PSScriptRoot 'vault_wizard_install.ps1')`"",
              "-Msi", "`"$TestMsi`"", "-AllowInstalled", "-NoElevate", "-KeepVendorPrompts", "-UnknownStuckSec", "8",
              "-TimeoutSec", "120", "-StuckDir", "`"$dir`"", "-Log", "`"$logf`"")
    if ($mode -eq "hidden desktop") { $argv += "-HiddenDesktop" }
    $p = Start-Process powershell.exe -ArgumentList $argv -PassThru -Wait -WindowStyle Hidden
    $pngs = @(Get-ChildItem -LiteralPath $dir -Filter "window*.png" -ErrorAction SilentlyContinue)
    $left = @(Get-CimInstance Win32_Process -Filter "Name='msiexec.exe'" | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($TestMsi) })
    Check ($p.ExitCode -eq 5) "[$mode] stuck -> exit code 5 (got $($p.ExitCode))"
    Check ($pngs.Count -ge 1 -and ($pngs | Where-Object { $_.Length -gt 10000 })) "[$mode] a real screenshot of the setup window ($($pngs.Count) png)"
    Check (Test-Path (Join-Path $dir "windows.txt")) "[$mode] window text saved"
    Check ($left.Count -eq 0) "[$mode] the setup was closed -- nothing left running"
    foreach ($m in $left) { Stop-Process -Id $m.ProcessId -Force -ErrorAction SilentlyContinue }
    Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -Path "$dir.*" -Force -ErrorAction SilentlyContinue
}

if ($fail) { Write-Host "$fail check(s) FAILED"; exit 1 }
Write-Host "all checks passed"; exit 0
