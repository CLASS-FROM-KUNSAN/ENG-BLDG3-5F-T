# Install VeraCrypt by opening the REAL MSI setup wizard and driving it (no `msiexec /qn`).
#
# User decision (2026-12-13): show the actual "VeraCrypt <ver> Setup" window and click through it:
#   Next -> [x] I accept -> Next -> Next -> Install -> (progress) -> Finish
# Control names come from the MSI's own Dialog/Control tables (WixUI_InstallDir, ProductLanguage 1033).
# "&" accelerators are stripped before matching. Back/Remove/Repair/Change are never clicked.
#
# HOW A BUTTON IS PRESSED (measured 2026-12-14 on the real MSI UI with another window in front):
#   BM_CLICK             -> does NOT work when the setup window is not active (2/2 failed; the
#                           Finish page stayed up -- what a classroom PC showed when someone clicked
#                           the console). The old driver also *believed* it had clicked and left.
#   UIA Invoke           -> not offered (MSI buttons appear as Pane)
#   WM_COMMAND(BN_CLICKED) posted to the dialog with the button's control id -> WORKS without focus
# So every press goes down a ladder and is VERIFIED before moving on:
#   1) WM_COMMAND to the dialog   2) bring the dialog to the front, then BM_CLICK   3) UIA patterns
#   verified = the button's window is gone/hidden (page changed) or the msiexec process exited.
# Finish is done only when msiexec has EXITED. If every press fails and the install is confirmed
# (VeraCrypt.exe present + MSI log says success), WM_CLOSE, then end the setup UI process -- the
# install is already committed at that page, so nothing is lost.
#
# POPUPS: windows of our msiexec, of any msiexec started after it (custom-action hosts), and dialogs
# owned by those. Decided by their text:
#   restart / reboot          -> No   (never restart a classroom PC from here; /norestart too)
#   "cancel" confirmation      -> No   (never cancel)
#   error with Retry           -> Retry (3x per message), then OK
#   files in use               -> OK / Ignore
#   anything else unknown      -> its full text goes to the log once; left alone
#
# TIME: the limit is IDLE time (no change on screen), so a slow PC is not cut off mid-install; plus
# a hard cap. Elevation: UIPI blocks a non-elevated process from pressing an elevated window, so the
# whole script runs elevated (one UAC approval -- the secure desktop cannot be automated).
#
# Exit codes: 0 installed + wizard closed, 4 installed but the wizard had to be closed by force,
#             1 not installed, 2 bad arguments, 5 STUCK -- screenshots + window text left in -StuckDir,
#             setup closed (the caller uploads them and opens a GitHub issue).
#
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\vault_wizard_install.ps1 -Msi <path.msi>
# Tests dot-source it (". .\vault_wizard_install.ps1") to get the functions without running main.

param(
    [string]$Msi = "",
    [int]$TimeoutSec = 600,          # idle limit (no change on screen)
    [int]$HardCapSec = 2700,         # absolute limit (45 min)
    [string]$Log = "",
    [int]$StepDelayMs = 0,           # demo: wait before each action so a person can watch (0 = normal)
    [switch]$KeepVendorPrompts,      # do NOT switch off VeraCrypt's own SYSTEM questions (see transform)
    [switch]$ForceUidFallback,       # test: skip the name search entirely, drive by control IDs only
    [switch]$ChaosX,                 # test: press X once on every new page -> popup -> back (see X survey)
    [string]$StuckDir = "",          # where a stuck run leaves screenshots + window text (exit code 5)
    [int]$UnknownStuckSec = 60,      # an unknown window (nothing safe to press) this long = stuck
    [switch]$HiddenDesktop,          # run the whole wizard on a separate, invisible desktop
    [switch]$OnHiddenDesktop,        # internal: this instance already runs on that desktop
    [switch]$AllowInstalled,         # test only: run even if VeraCrypt is installed (maintenance UI)
    [switch]$NoElevate
)

$ErrorActionPreference = "Stop"
if (-not $Log) { $Log = Join-Path ([IO.Path]::GetTempPath()) "syncnote_veracrypt_wizard.log" }

function Say([string]$m) {
    $line = "{0:HH:mm:ss} {1}" -f (Get-Date), $m
    Write-Host $line
    try { Add-Content -LiteralPath $Log -Value $line -Encoding UTF8 } catch { }
}

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
if (-not ("SyncNote.Wiz" -as [type])) {
    Add-Type -Namespace SyncNote -Name Wiz -MemberDefinition @"
[DllImport("user32.dll")] public static extern System.IntPtr SendMessage(System.IntPtr h, int m, System.IntPtr w, System.IntPtr l);
[DllImport("user32.dll")] public static extern bool PostMessage(System.IntPtr h, int m, System.IntPtr w, System.IntPtr l);
[DllImport("user32.dll")] public static extern int GetDlgCtrlID(System.IntPtr h);
[DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(System.IntPtr h, System.Text.StringBuilder s, int n);
[DllImport("user32.dll")] public static extern System.IntPtr GetParent(System.IntPtr h);
[DllImport("user32.dll")] public static extern System.IntPtr GetAncestor(System.IntPtr h, uint f);
[DllImport("user32.dll")] public static extern bool IsWindow(System.IntPtr h);
[DllImport("user32.dll")] public static extern bool IsWindowVisible(System.IntPtr h);
[DllImport("user32.dll")] public static extern bool IsWindowEnabled(System.IntPtr h);
[DllImport("user32.dll")] public static extern System.IntPtr GetForegroundWindow();
[DllImport("user32.dll")] public static extern bool SetForegroundWindow(System.IntPtr h);
[DllImport("user32.dll")] public static extern bool BringWindowToTop(System.IntPtr h);
[DllImport("user32.dll")] public static extern bool ShowWindow(System.IntPtr h, int c);
[DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(System.IntPtr h, out uint pid);
[DllImport("user32.dll")] public static extern bool AttachThreadInput(uint a, uint b, bool attach);
[DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
[DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, System.UIntPtr extra);
[DllImport("user32.dll")] public static extern int GetWindowLong(System.IntPtr h, int i);
[DllImport("user32.dll")] public static extern System.IntPtr GetDlgItem(System.IntPtr h, int id);
public delegate bool EnumProc(System.IntPtr h, System.IntPtr l);
[DllImport("user32.dll")] public static extern bool EnumChildWindows(System.IntPtr p, EnumProc f, System.IntPtr l);
[DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc f, System.IntPtr l);
[DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(System.IntPtr h, System.Text.StringBuilder s, int n);
public static System.IntPtr[] TopWindows(uint pid) {
    var list = new System.Collections.Generic.List<System.IntPtr>();
    EnumWindows(delegate (System.IntPtr h, System.IntPtr l) {
        uint p; GetWindowThreadProcessId(h, out p);
        if (p == pid && IsWindowVisible(h)) { list.Add(h); }
        return true;
    }, System.IntPtr.Zero);
    return list.ToArray();
}
public static string Text(System.IntPtr h) {
    var sb = new System.Text.StringBuilder(256); GetWindowText(h, sb, 256); return sb.ToString();
}
[StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
[DllImport("user32.dll")] public static extern bool GetWindowRect(System.IntPtr h, out RECT r);
[DllImport("user32.dll")] public static extern bool PrintWindow(System.IntPtr h, System.IntPtr hdc, uint flags);
[StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
public struct STARTUPINFO { public int cb; public string lpReserved; public string lpDesktop; public string lpTitle;
  public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags; public short wShowWindow, cbReserved2;
  public System.IntPtr lpReserved2, hStdInput, hStdOutput, hStdError; }
[StructLayout(LayoutKind.Sequential)] public struct PROCESS_INFORMATION { public System.IntPtr hProcess, hThread; public int dwProcessId, dwThreadId; }
[DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)] public static extern System.IntPtr CreateDesktop(string name, System.IntPtr dev, System.IntPtr mode, int flags, uint access, System.IntPtr sa);
[DllImport("user32.dll")] public static extern bool CloseDesktop(System.IntPtr h);
[DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] public static extern bool CreateProcess(string app, string cmd, System.IntPtr pa, System.IntPtr ta, bool inherit, uint flags, System.IntPtr env, string dir, ref STARTUPINFO si, out PROCESS_INFORMATION pi);
[DllImport("kernel32.dll")] public static extern uint WaitForSingleObject(System.IntPtr h, uint ms);
[DllImport("kernel32.dll")] public static extern bool GetExitCodeProcess(System.IntPtr h, out uint code);
[DllImport("kernel32.dll")] public static extern bool CloseHandle(System.IntPtr h);
public static System.IntPtr[] Children(System.IntPtr p) {
    var list = new System.Collections.Generic.List<System.IntPtr>();
    EnumChildWindows(p, delegate (System.IntPtr h, System.IntPtr l) { list.Add(h); return true; }, System.IntPtr.Zero);
    return list.ToArray();
}
"@
}
$AE    = [System.Windows.Automation.AutomationElement]
$Scope = [System.Windows.Automation.TreeScope]
$Win32 = [SyncNote.Wiz]   # not $W: PowerShell names ignore case, a loop $w would overwrite it
$WM_COMMAND = 0x0111; $WM_CLOSE = 0x0010; $BM_GETCHECK = 0x00F0; $BM_SETCHECK = 0x00F1; $BM_CLICK = 0x00F5

function Norm([string]$s) {
    if ($null -eq $s) { return "" }
    # strip accelerators: "&Next", Korean "no(&N)" / "No(N)" -> "next", "\uC544\uB2C8\uC694" / "no"
    return (($s -replace "&", "") -replace "\s*\([a-z]\)\s*$", "").Trim().ToLowerInvariant()
}

# Standard Windows message boxes (#32770) take their button text from the WINDOWS language -- on a
# Korean PC Korean yes/no, not "Yes"/"No" (seen: a VeraCrypt question with a Korean title). Their buttons have
# fixed control ids, so name them by id (language-independent). Words are only a fallback.
$MsgBoxIds = @{ 1 = "ok"; 2 = "cancel"; 3 = "abort"; 4 = "retry"; 5 = "ignore"; 6 = "yes"; 7 = "no" }
# Korean button labels (Windows-language buttons), kept as \uXXXX: this file must stay
# ASCII (PowerShell 5.1 reads BOM-less UTF-8 as the ANSI code page; the offline packer embeds it).
$Words = @{}
foreach ($kv in @(@("\uC608", "yes"), @("\uC544\uB2C8\uC694", "no"), @("\uC544\uB2C8\uC624", "no"), @("\uD655\uC778", "ok"), @("\uCDE8\uC18C", "cancel"), @("\uB2E4\uC2DC \uC2DC\uB3C4", "retry"), @("\uBB34\uC2DC", "ignore"), @("\uB9C8\uCE68", "finish"), @("\uB2E4\uC74C", "next"), @("\uC124\uCE58", "install"), @("\uB4A4\uB85C", "back"))) {
    $Words[[regex]::Unescape($kv[0])] = $kv[1]
}

function Class-Of([IntPtr]$h) {
    $sb = New-Object System.Text.StringBuilder 64
    [void]$Win32::GetClassName($h, $sb, 64)
    return $sb.ToString()
}

function Canonical($el, [string]$n) {
    try {
        $h = Hwnd $el
        if ($h -ne [IntPtr]::Zero) {
            $parent = $Win32::GetParent($h)
            if ($parent -ne [IntPtr]::Zero -and (Class-Of $parent) -eq "#32770") {
                $id = $Win32::GetDlgCtrlID($h)
                if ($MsgBoxIds.ContainsKey($id) -and (Class-Of $h) -eq "Button") { return $MsgBoxIds[$id] }
            }
        }
    } catch { }
    if ($Words.ContainsKey($n)) { return $Words[$n] }
    return $n
}

function Hwnd($el) {
    # Works for a UIA element or a raw window handle (the fast Win32 pass passes handles).
    if ($el -is [IntPtr]) { return $el }
    try { return [IntPtr]$el.Current.NativeWindowHandle } catch { return [IntPtr]::Zero }
}

function Uia-Of($el, [IntPtr]$h) {
    if ($el -isnot [IntPtr]) { return $el }
    try { return $AE::FromHandle($h) } catch { return $null }
}

function Wait-Checked([IntPtr]$h, [int]$ms = 1000) {
    $end = (Get-Date).AddMilliseconds($ms)
    while ((Get-Date) -lt $end) { if (Is-Checked $h) { return $true }; Start-Sleep -Milliseconds 20 }
    return (Is-Checked $h)
}

function Gone([IntPtr]$h, $proc) {
    # The press took effect: the button's window was destroyed/hidden (page changed) or setup exited.
    if ($proc -and $proc.HasExited) { return $true }
    if ($h -eq [IntPtr]::Zero) { return $false }
    return (-not $Win32::IsWindow($h)) -or (-not $Win32::IsWindowVisible($h))
}

function Wait-Gone([IntPtr]$h, $proc, [int]$ms = 4000) {
    $end = (Get-Date).AddMilliseconds($ms)
    while ((Get-Date) -lt $end) { if (Gone $h $proc) { return $true }; Start-Sleep -Milliseconds 20 }   # IsWindow is cheap
    return (Gone $h $proc)
}

function Bring-ToFront([IntPtr]$h) {
    # Foreground lock: attach to the current foreground thread and tap ALT so SetForegroundWindow is allowed.
    $top = $Win32::GetAncestor($h, 2)                     # GA_ROOT
    if ($top -eq [IntPtr]::Zero) { $top = $h }
    $fg = $Win32::GetForegroundWindow()
    [uint32]$dummy = 0
    $me = $Win32::GetCurrentThreadId()
    $fgThread = $Win32::GetWindowThreadProcessId($fg, [ref]$dummy)
    $attached = $false
    if ($fgThread -and $fgThread -ne $me) { $attached = $Win32::AttachThreadInput($me, $fgThread, $true) }
    try {
        $Win32::keybd_event(0x12, 0, 0, [UIntPtr]::Zero); $Win32::keybd_event(0x12, 0, 2, [UIntPtr]::Zero)   # ALT down/up
        [void]$Win32::ShowWindow($top, 5)                 # SW_SHOW
        [void]$Win32::BringWindowToTop($top)
        [void]$Win32::SetForegroundWindow($top)
    } finally {
        if ($attached) { [void]$Win32::AttachThreadInput($me, $fgThread, $false) }
    }
    return ($Win32::GetForegroundWindow() -eq $top)
}

# X-button survey (2026-12-14, MSI Dialog + ControlEvent tables, verified live in maintenance mode):
# X / Alt+F4 / WM_CLOSE on a page fires that page's Control_Cancel. On every wizard page (Welcome,
# License, InstallDir, VerifyReady, Progress, Prepare, Resume, Maintenance*) that is "Cancel" ->
# SpawnDialog CancelDlg ("Are you sure you want to cancel?"): No = EndDialog Return (back to the same
# page -- measured), Yes = Exit. On CancelDlg itself X = No (back). OutOfDisk/InvalidDir/DiskCost: X = OK
# (back). BrowseDlg: X = Cancel (back). FilesInUse: X = Retry. ExitDialog/UserExit/FatalError: X = Finish.
# TRAPS: WaitForCostingDlg X = "Return" = EndDialog EXIT (ends the install, no confirmation), and
# MsiRMFilesInUse X = Cancel = EXIT. So these names are never pressed, and WM_CLOSE is only ever sent
# to a page that shows Finish. Full table: docs/TROUBLESHOOTING.md (VeraCrypt setup window).
$NeverPress = @("return", "exit", "yes", "cancel", "back", "remove", "repair", "change")

function Press($el, [string]$what, $proc) {
    # Press a Win32 button down the ladder; returns the method that took effect, or "" if none did.
    if ($NeverPress -contains ($what -replace "\(uid\)$", "")) { return "" }      # defense in depth
    $h = Hwnd $el
    if ($h -eq [IntPtr]::Zero) { return "" }
    # A modal popup opened since we decided (e.g. someone pressed X): its page is now disabled. A posted
    # WM_COMMAND can still reach a disabled window, so do not press -- the next pass handles the popup.
    $root = $Win32::GetAncestor($h, 2)
    if ($root -ne [IntPtr]::Zero -and -not $Win32::IsWindowEnabled($root)) { return "" }
    if (-not $Win32::IsWindowEnabled($h)) { return "" }
    # Already gone before we pressed (closed by a person, or the page moved on): NOT our press -- do not
    # take credit (seen in a demo log: "finish: parent=0 id=0" yet reported as pressed).
    if (-not $Win32::IsWindow($h) -or -not $Win32::IsWindowVisible($h)) { return "already-closed(not pressed by us)" }
    $parent = $Win32::GetParent($h)
    if ($parent -eq [IntPtr]::Zero) { $parent = $Win32::GetAncestor($h, 1) }      # GA_PARENT
    $id = $Win32::GetDlgCtrlID($h)
    if ($StepDelayMs -gt 0) { Say "  (${what}: hwnd=$h parent=$parent id=$id)" }
    if ($parent -ne [IntPtr]::Zero) {
        # The control id may legitimately be 0 (an MSI dialog numbers its controls); the dialog also gets
        # the button's hwnd in lParam. (A demo log showed WM_COMMAND skipped on Finish by an "id != 0" test.)
        [void]$Win32::PostMessage($parent, $WM_COMMAND, [IntPtr]$id, $h)      # HIWORD 0 = BN_CLICKED
        $t0 = Get-Date
        if (Wait-Gone $h $proc 4000) { return "wm_command(id=$id, $([int]((Get-Date) - $t0).TotalMilliseconds) ms)" }
    }
    $front = Bring-ToFront $h
    [void]$Win32::SendMessage($h, $BM_CLICK, [IntPtr]::Zero, [IntPtr]::Zero)
    if (Wait-Gone $h $proc) { return "front+bm_click(front=$front)" }
    $o = $null
    try {
        $u = Uia-Of $el $h
        if ($u -and $u.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$o)) {
            $o.Invoke(); if (Wait-Gone $h $proc) { return "uia_invoke" }
        }
    } catch { }
    return ""
}

function Is-Checked([IntPtr]$h) { return ($Win32::SendMessage($h, $BM_GETCHECK, [IntPtr]::Zero, [IntPtr]::Zero)).ToInt64() -eq 1 }

function Check-Box($el) {
    # Tick a checkbox and VERIFY the state. Returns the method, or "" if it would not stick.
    $h = Hwnd $el
    if ($h -eq [IntPtr]::Zero) { return "" }
    if (Is-Checked $h) { return "already" }
    $parent = $Win32::GetParent($h); $id = $Win32::GetDlgCtrlID($h)
    $front = Bring-ToFront $h
    [void]$Win32::SendMessage($h, $BM_CLICK, [IntPtr]::Zero, [IntPtr]::Zero)
    if (Wait-Checked $h 600) { return "front+bm_click(front=$front)" }      # polled, not a fixed 300 ms
    [void]$Win32::SendMessage($h, $BM_SETCHECK, [IntPtr]1, [IntPtr]::Zero)  # set the state, then tell MSI
    if ($parent -ne [IntPtr]::Zero) { [void]$Win32::PostMessage($parent, $WM_COMMAND, [IntPtr]$id, $h) }
    if (Wait-Checked $h 600) { return "bm_setcheck+wm_command" }
    $o = $null
    try {
        $u = Uia-Of $el $h
        if ($u -and $u.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$o)) {
            $o.Toggle(); if (Wait-Checked $h 600) { return "uia_toggle" }
        }
    } catch { }
    return ""
}

$Walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$WindowType = [System.Windows.Automation.ControlType]::Window

function Child-Elements($el) {
    $out = @()
    $c = $Walker.GetFirstChild($el)
    while ($c) { $out += $c; $c = $Walker.GetNextSibling($c) }
    return $out
}

function Controls($win) {
    # [name -> element] of visible, enabled controls of THIS dialog, plus its visible text. Stops at
    # nested windows: measured -- an MSI modal popup (e.g. "Are you sure you want to cancel?") shows
    # up in UIA as a Window NESTED inside the (disabled) wizard, not as a separate top-level window.
    $map = @{}; $text = New-Object System.Collections.Generic.List[string]
    $stack = New-Object System.Collections.Stack
    foreach ($c in (Child-Elements $win)) { $stack.Push($c) }
    while ($stack.Count) {
        $e = $stack.Pop()
        try {
            $c = $e.Current
            if ($c.ControlType -eq $WindowType) { continue }        # a nested dialog: its own Controls
            if (-not $c.IsOffscreen) {
                $n = Norm $c.Name
                if ($n) { $text.Add($n) }
                $k = if ($n) { Canonical $e $n } else { "" }
                if ($k -and $c.IsEnabled -and -not $map.ContainsKey($k)) { $map[$k] = $e }
            }
        } catch { continue }
        foreach ($k in (Child-Elements $e)) { $stack.Push($k) }
    }
    return @{ map = $map; text = (($text | Sort-Object) -join " | ") }
}

function Dialogs($top) {
    # The top-level setup window and every window nested in it, innermost (topmost popup) FIRST.
    $found = New-Object System.Collections.Generic.List[object]
    $stack = New-Object System.Collections.Stack
    $stack.Push($top)
    while ($stack.Count) {
        $e = $stack.Pop()
        try { if ($e -eq $top -or $e.Current.ControlType -eq $WindowType) { $found.Add($e) } } catch { continue }
        foreach ($k in (Child-Elements $e)) { $stack.Push($k) }
    }
    $arr = $found.ToArray(); [array]::Reverse($arr)
    return $arr
}

function Setup-Windows($procs) {
    $out = @()
    foreach ($p in $procs) {
        try {
            $c = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, [int]$p.Id)
            foreach ($top in $AE::RootElement.FindAll($Scope::Children, $c)) { $out += (Dialogs $top) }
        } catch { }
    }
    return $out
}

function Decide([hashtable]$ctl, [hashtable]$retries) {
    # Which control to act on in this window: @{kind; name} or $null. Pure function of what is visible.
    $m = $ctl.map; $t = $ctl.text
    if ($t -match "restart|reboot|\uB2E4\uC2DC \uC2DC\uC791|\uC7AC\uBD80\uD305|\uC7AC\uC2DC\uC791") { if ($m.ContainsKey("no")) { return @{ kind = "press"; name = "no" } } }
    # Optional extras the installer offers (measured: VeraCrypt asks "Do you want to view the tutorial?"
    # after copying files and WAITS) -- decline. Known topics only; an unknown yes/no stays untouched.
    if ($t -match "tutorial|user guide|beginner|donat|release notes|readme|\uD29C\uD1A0\uB9AC\uC5BC|\uC0AC\uC6A9\uC790 \uC548\uB0B4|\uC0AC\uC6A9 \uC124\uBA85\uC11C|\uCD08\uBCF4|\uAE30\uBD80") {
        if ($m.ContainsKey("no")) { return @{ kind = "press"; name = "no" } }
    }
    if ($t -match "are you sure you want to cancel|cancel .*installation|\uCDE8\uC18C\uD558\uC2DC\uACA0\uC2B5\uB2C8\uAE4C") {
        if ($m.ContainsKey("no")) { return @{ kind = "press"; name = "no" } }
    }
    if ($m.ContainsKey("finish"))  { return @{ kind = "press"; name = "finish" } }
    if ($m.ContainsKey("install")) { return @{ kind = "press"; name = "install" } }
    $lic = "i accept the terms in the license agreement"
    if ($m.ContainsKey($lic)) {
        $h = Hwnd $m[$lic]
        if ($h -ne [IntPtr]::Zero -and -not (Is-Checked $h)) { return @{ kind = "check"; name = $lic } }
    }
    if ($m.ContainsKey("next"))   { return @{ kind = "press"; name = "next" } }
    if ($m.ContainsKey("retry")) {
        $k = "retry:" + $t
        if (-not $retries.ContainsKey($k)) { $retries[$k] = 0 }
        if ($retries[$k] -lt 3) { $retries[$k]++; return @{ kind = "press"; name = "retry" } }
    }
    foreach ($n in @("ok", "ignore")) { if ($m.ContainsKey($n)) { return @{ kind = "press"; name = $n } } }
    return $null
}

function New-QuietVendorTransform([string]$Msi, [string]$Mst) {
    # VeraCrypt's own install code (custom action, deferred = runs as SYSTEM) asks "Do you want to view
    # the tutorial?" when it thinks the install is interactive: measured, the MSI passes
    # "UILEVEL=[UILevel]" to it (CustomAction PreInst_SetData) and it logs "UILEVEL = '5', bSilent = '0'".
    # That box is a SYSTEM window -- Windows (UIPI) drops our presses from an admin process (measured:
    # WM_COMMAND, BM_CLICK, UIA all ignored), only a human click works. So, without touching the wizard
    # (still the real full-UI window, still driven here), a transform makes ONLY that hand-off say
    # UILEVEL=2: the vendor code then runs silent and asks nothing. The MSI and its signature stay as
    # they are (a transform is a separate file applied with TRANSFORMS=).
    $wi = New-Object -ComObject WindowsInstaller.Installer
    $work = Join-Path ([IO.Path]::GetTempPath()) ("vc-mst-" + [Guid]::NewGuid().ToString("N") + ".msi")
    Copy-Item -LiteralPath $Msi -Destination $work
    try {
        $db = $wi.OpenDatabase($work, 1)                         # transact
        $v = $db.OpenView("SELECT ``Target`` FROM ``CustomAction`` WHERE ``Action`` = 'PreInst_SetData'")
        [void]$v.Execute(); $r = $v.Fetch()   # [void]: COM calls emit values that would join the return
        if ($null -eq $r) { return $null }          # not "-not $r": a COM record can look empty to PowerShell
        $t = $r.StringData(1); [void]$v.Close()
        if ($t -notmatch "UILEVEL=\[UILevel\]") { return $null }
        $new = $t -replace "UILEVEL=\[UILevel\]", "UILEVEL=2"
        if ($new -match "'") { return $null }
        $u = $db.OpenView("UPDATE ``CustomAction`` SET ``Target`` = '$new' WHERE ``Action`` = 'PreInst_SetData'")
        [void]$u.Execute(); [void]$u.Close()
        [void]$db.Commit()
        $orig = $wi.OpenDatabase($Msi, 0)
        [void]$db.GenerateTransform($orig, $Mst)
        [void]$db.CreateTransformSummaryInfo($orig, $Mst, 0, 0)
        return $Mst
    } finally {
        $db = $null; $orig = $null; [GC]::Collect(); [GC]::WaitForPendingFinalizers()
        Remove-Item -LiteralPath $work -Force -ErrorAction SilentlyContinue
    }
}

# --- code-based fallback: the buttons' real control IDs (when the name search finds nothing) ------------
# Measured on the real wizard (2026-12-14): an MSI dialog gives each control a FIXED id per control
# NAME (Next is 2788 on every page, Finish 2764 on ExitDialog and UserExit, No/Yes 2792/2793 -- the
# MSI string pool), independent of the language of the labels. The dialog's default button
# (DM_GETDEFID) is NOT safe to press blindly: the MSI Dialog table makes Cancel the default on
# ProgressDlg/PrepareDlg and Repair on VerifyReadyDlg. So only an explicit list of ids may be pressed,
# and only for the MSI this table was measured on (pinned SHA-256 -- vault.py pins the same file).
$UidTable = @{
    sha256  = "6b0dbcc1d6910ec9f045689dd29172b4ae825b5fdcdae1a2d5f1e5b692782265"   # VeraCrypt_Setup_x64_1.26.31.msi
    finish  = 2764; install = 2821; next = 2788; no = 2792
    never   = @(2726, 2766, 2793, 2914, 2915, 2920)       # Cancel, Back, Yes, Change, Repair, Remove
}
$UidReady = $false        # set in main once the MSI hash matches $UidTable.sha256

function Child-Info([IntPtr]$dlg) {
    # Win32 only (no UIA, no labels): id, visible, enabled, button style, checked -- per child window.
    $out = @()
    foreach ($h in [SyncNote.Wiz]::Children($dlg)) {
        $out += @{ h = $h; id = $Win32::GetDlgCtrlID($h); vis = $Win32::IsWindowVisible($h)
                   en = $Win32::IsWindowEnabled($h); bs = ($Win32::GetWindowLong($h, -16) -band 0xF) }
    }
    return $out
}

function Decide-ByUid([IntPtr]$dlg) {
    # Which control (by id) to act on, or $null. Same priority as Decide: finish > install > license
    # checkbox > next > "no" on the cancel confirmation. Never anything in $UidTable.never.
    if (-not $UidReady -or $dlg -eq [IntPtr]::Zero) { return $null }
    $kids = Child-Info $dlg
    $live = @{}
    foreach ($k in $kids) { if ($k.vis) { $live[$k.id] = $k } }
    function Ok($id) { return $live.ContainsKey($id) -and $live[$id].en -and ($UidTable.never -notcontains $id) }
    if (Ok $UidTable.finish)  { return @{ kind = "press"; id = $UidTable.finish;  name = "finish(uid)" } }
    if (Ok $UidTable.install) { return @{ kind = "press"; id = $UidTable.install; name = "install(uid)" } }
    if ($live.ContainsKey($UidTable.next) -and -not $live[$UidTable.next].en) {
        # Next is shown but disabled: the license page -- tick the one unchecked checkbox (by TYPE).
        $boxes = @($kids | Where-Object { $_.vis -and $_.en -and ($_.bs -eq 2 -or $_.bs -eq 3) -and -not (Is-Checked $_.h) })
        if ($boxes.Count -eq 1) { return @{ kind = "check"; id = $boxes[0].id; name = "license-checkbox(uid)" } }
    }
    if (Ok $UidTable.next) { return @{ kind = "press"; id = $UidTable.next; name = "next(uid)" } }
    if ((Ok $UidTable.no) -and $live.ContainsKey(2793)) { return @{ kind = "press"; id = $UidTable.no; name = "no(uid)" } }
    return $null
}

function Act-ById([IntPtr]$dlg, [hashtable]$d, $proc) {
    # Code-based press: GetDlgItem(dialog, id) -> same ladder and verification as by name.
    $h = $Win32::GetDlgItem($dlg, [int]$d.id)
    if ($h -eq [IntPtr]::Zero) { return "" }
    $el = $AE::FromHandle($h)
    if ($d.kind -eq "check") { return (Check-Box $el) }
    return (Press $el $d.name $proc)
}

# --- Finish fast path --------------------------------------------------------------------------------
# Measured on the real Finish page: one UIA tick (enumerate + read every control) = 40 ms, while a Win32
# check GetDlgItem(dialog, 2764) = 0.017 ms; WM_COMMAND Finish -> msiexec gone = 43 ms. The main loop
# used to sleep 400 ms between UIA ticks, so Finish waited up to ~0.4 s just to be NOTICED. Now the
# sleep is cut into 25 ms slices and each slice runs this cheap check; Finish is pressed as soon as it
# shows. Identity: the measured control id (pinned MSI) or, otherwise, its label read via Win32 text.
function Find-FinishFast($proc) {
    foreach ($top in [SyncNote.Wiz]::TopWindows([uint32]$proc.Id)) {
        if (-not $Win32::IsWindowEnabled($top)) { continue }           # a modal popup is up -- not now
        if ($UidReady) {
            $h = $Win32::GetDlgItem($top, $UidTable.finish)
            if ($h -ne [IntPtr]::Zero -and $Win32::IsWindowVisible($h) -and $Win32::IsWindowEnabled($h)) { return $h }
        }
        foreach ($h in [SyncNote.Wiz]::Children($top)) {
            if (-not ($Win32::IsWindowVisible($h) -and $Win32::IsWindowEnabled($h))) { continue }
            $n = Norm ([SyncNote.Wiz]::Text($h))
            if ($n -eq "finish" -or ($Words.ContainsKey($n) -and $Words[$n] -eq "finish")) { return $h }
        }
    }
    return [IntPtr]::Zero
}

# --- fast Win32 pass: every page and popup, every 25 ms ----------------------------------------------
# Same policy (Decide) and the same id fallback (Decide-ByUid), but the page is read with Win32 only
# (child ids, text, state -- hundredths of a ms) instead of a 40 ms UIA tick every 400 ms. Each press
# used to wait for the next UIA tick to even notice the next page; now the next page is acted on within
# ~25 ms. The UIA pass stays as a backup (and for the idle timer / logging unknown windows) and does not
# act while the fast pass is acting -- two actors on one page could press Next twice.
function Controls-Win32([IntPtr]$top) {
    $map = @{}; $text = New-Object System.Collections.Generic.List[string]
    foreach ($h in [SyncNote.Wiz]::Children($top)) {
        if (-not $Win32::IsWindowVisible($h)) { continue }
        $n = Norm ([SyncNote.Wiz]::Text($h))
        if ($n) { $text.Add($n) }
        $k = if ($n) { Canonical $h $n } else { "" }
        if ($k -and $Win32::IsWindowEnabled($h) -and -not $map.ContainsKey($k)) { $map[$k] = $h }
    }
    return @{ map = $map; text = (($text | Sort-Object) -join " | ") }
}

$ChaosDone = @{}

function Fast-Pass($procs, [hashtable]$retries, $proc) {
    # Act on the first actionable setup window. Returns "<what> -> <how>" or "" when nothing to do.
    foreach ($p in $procs) {
        foreach ($top in [SyncNote.Wiz]::TopWindows([uint32]$p.Id)) {
            if (-not $Win32::IsWindowEnabled($top)) { continue }       # a modal popup is up: it goes first
            $ctl = Controls-Win32 $top
            if ($ChaosX) {
                # TEST: press X once per page. Only where X = Cancel -> "are you sure?" (has Cancel, no
                # Return/Finish/Yes) -- never on WaitForCostingDlg or MsiRMFilesInUse (X ends the install).
                $pageKey = (($ctl.text -split " \| ") | Where-Object { $_ -notmatch "status:|copying|updating|validating|creating|registering|writing|removing|starting|stopping|generating|publishing|installing new|computing" }) -join "|"
                $m = $ctl.map
                if (-not $ChaosDone.ContainsKey($pageKey) -and $m.ContainsKey("cancel") -and -not ($m.ContainsKey("return") -or $m.ContainsKey("finish") -or $m.ContainsKey("yes"))) {
                    $ChaosDone[$pageKey] = 1
                    [void]$Win32::PostMessage($top, 0x0112, [IntPtr]0xF060, [IntPtr]::Zero)   # WM_SYSCOMMAND SC_CLOSE
                    return "chaos: pressed X on '$($ctl.text.Substring(0, [Math]::Min(60, $ctl.text.Length)))'"
                }
            }
            $d = if ($ForceUidFallback) { $null } else { Decide $ctl $retries }
            if ($d) {
                $label = "$($d.kind) [$($d.name)]"
                $target = $ctl.map[$d.name]
            } else {
                $u = Decide-ByUid $top
                if (-not $u) { continue }
                $d = $u
                $label = "$($u.kind) id=$($u.id) [$($u.name)]"
                $target = $Win32::GetDlgItem($top, [int]$u.id)
            }
            if ($StepDelayMs -gt 0) {
                Say "page: $($ctl.text.Substring(0, [Math]::Min(110, $ctl.text.Length)))"
                Say "  -> next action: $label in $([Math]::Round($StepDelayMs / 1000, 1)) s"
                Start-Sleep -Milliseconds $StepDelayMs
            }
            $t0 = Get-Date
            $how = if ($d.kind -eq "check") { Check-Box $target } else { Press $target ([string]$d.name) $proc }
            if (-not $how) { return "$label did not take effect (will retry)" }
            return ("{0} -> {1} [{2:N0} ms]" -f $label, $how, ((Get-Date) - $t0).TotalMilliseconds)
        }
    }
    return ""
}

# --- stuck: screenshot + window text, then close (user decision 2026-12-15) ------------------------------
# A stuck run (no change for TimeoutSec, an unknown window for UnknownStuckSec, or the hard cap) saves a
# picture of EACH setup window (PrintWindow -- only these windows, never the rest of the screen, and it
# works on a hidden desktop too) plus all their text, ends the setup process we started (Windows
# Installer rolls back a half-done install), and exits 5. The Python side uploads the pictures and
# opens a GitHub issue (vault.report_stuck_install).
function Save-Stuck($procs, [string]$dir, [string]$why) {
    Add-Type -AssemblyName System.Drawing
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $lines = New-Object System.Collections.Generic.List[string]
    $lines.Add("reason: $why"); $lines.Add("desktop: " + $(if ($OnHiddenDesktop) { "hidden" } else { "user" }))
    $n = 0
    foreach ($p in $procs) {
        foreach ($top in [SyncNote.Wiz]::TopWindows([uint32]$p.Id)) {
            $r = New-Object SyncNote.Wiz+RECT
            if (-not [SyncNote.Wiz]::GetWindowRect($top, [ref]$r)) { continue }
            $w = $r.Right - $r.Left; $hgt = $r.Bottom - $r.Top
            # msiexec keeps tiny untitled helper windows (measured on the hidden desktop) -- skip them
            if ($w -lt 100 -or $hgt -lt 50) { continue }
            if (-not [SyncNote.Wiz]::Text($top) -and -not (Controls-Win32 $top).text) { continue }
            $n++
            try {
                $bmp = New-Object System.Drawing.Bitmap $w, $hgt
                $g = [System.Drawing.Graphics]::FromImage($bmp)
                $hdc = $g.GetHdc()
                [void][SyncNote.Wiz]::PrintWindow($top, $hdc, 2)          # PW_RENDERFULLCONTENT
                $g.ReleaseHdc($hdc); $g.Dispose()
                $bmp.Save((Join-Path $dir ("window{0}.png" -f $n)), [System.Drawing.Imaging.ImageFormat]::Png)
                $bmp.Dispose()
            } catch { $lines.Add("window ${n}: screenshot failed: $($_.Exception.Message)") }
            $lines.Add(("window {0}: '{1}' enabled={2} :: {3}" -f $n, [SyncNote.Wiz]::Text($top),
                        $Win32::IsWindowEnabled($top), (Controls-Win32 $top).text))
        }
    }
    [IO.File]::WriteAllLines((Join-Path $dir "windows.txt"), $lines, (New-Object System.Text.UTF8Encoding($false)))
    return $n
}

function Run-OnHiddenDesktop() {
    # Create an invisible desktop, run THIS script there (it starts msiexec there too), wait, pass the
    # exit code through. Measured 2026-12-15: the real MSI UI is driven there with nothing on the user's
    # screen. Returns $null if the desktop could not be made (caller falls back to the user's desktop).
    $name = "SyncNoteSetup" + $PID
    $childStarted = $null
    $desk = [SyncNote.Wiz]::CreateDesktop($name, [IntPtr]::Zero, [IntPtr]::Zero, 0, 0x10000000, [IntPtr]::Zero)
    if ($desk -eq [IntPtr]::Zero) { return $null }
    try {
        $si = New-Object SyncNote.Wiz+STARTUPINFO
        $si.cb = [Runtime.InteropServices.Marshal]::SizeOf($si); $si.lpDesktop = "WinSta0\$name"
        $pi = New-Object SyncNote.Wiz+PROCESS_INFORMATION
        $ps = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
        $a = "-Msi '$Msi' -TimeoutSec $TimeoutSec -HardCapSec $HardCapSec -Log '$Log' -StepDelayMs $StepDelayMs " +
             "-UnknownStuckSec $UnknownStuckSec -NoElevate -OnHiddenDesktop"
        if ($StuckDir) { $a += " -StuckDir '$StuckDir'" }
        if ($ForceUidFallback) { $a += " -ForceUidFallback" }
        if ($ChaosX) { $a += " -ChaosX" }
        if ($KeepVendorPrompts) { $a += " -KeepVendorPrompts" }
        if ($AllowInstalled) { $a += " -AllowInstalled" }
        # The child has no console on this screen: keep everything it prints (errors too) next to the log.
        $childOut = [IO.Path]::ChangeExtension($Log, ".child.txt")
        $cmd = "`"$ps`" -NoProfile -ExecutionPolicy Bypass -Command `"& '$PSCommandPath' $a *> '$childOut'; exit `$LASTEXITCODE`""
        # lpCurrentDirectory must be a real folder: PowerShell turns $null into "" (measured: error 123)
        $ok = [SyncNote.Wiz]::CreateProcess($ps, $cmd, [IntPtr]::Zero, [IntPtr]::Zero, $false, 0x08000000,
                                            [IntPtr]::Zero, $PSScriptRoot, [ref]$si, [ref]$pi)
        if (-not $ok) { return $null }
        $childStarted = Get-Date
        Say "running the setup on a hidden desktop ($name) -- nothing will show on this screen"
        # INFINITE must be [uint32]::MaxValue: a bare 0xFFFFFFFF is Int32 -1 in PowerShell and the call
        # throws (measured: the parent died at once and left the child running unseen).
        [void][SyncNote.Wiz]::WaitForSingleObject($pi.hProcess, [uint32]::MaxValue)
        [uint32]$code = 0
        [void][SyncNote.Wiz]::GetExitCodeProcess($pi.hProcess, [ref]$code)
        [void][SyncNote.Wiz]::CloseHandle($pi.hProcess); [void][SyncNote.Wiz]::CloseHandle($pi.hThread)
        return [int]$code
    } finally {
        # Nothing may stay running where nobody can see it: end any setup we started there (msiexec /i
        # of this MSI, started after the child) -- also when the parent failed half way.
        $mine = Get-CimInstance Win32_Process -Filter "Name='msiexec.exe'" -ErrorAction SilentlyContinue |
                Where-Object { $_.CommandLine -and $_.CommandLine.Contains($Msi) -and $childStarted -and
                               $_.CreationDate -ge $childStarted.AddSeconds(-2) }
        foreach ($m in @($mine)) {
            try { Stop-Process -Id $m.ProcessId -Force -ErrorAction Stop; Say "ended a setup left on the hidden desktop (pid $($m.ProcessId))" } catch { }
        }
        [void][SyncNote.Wiz]::CloseDesktop($desk)
    }
}

function Install-Confirmed([string]$exe, [string]$msiLog) {
    if (-not (Test-Path -LiteralPath $exe)) { return $false }
    try {
        $tail = Get-Content -LiteralPath $msiLog -Tail 400 -ErrorAction Stop | Out-String
        return ($tail -match "Installation (completed successfully|success or error status: 0)")
    } catch { return $false }
}

# --- dot-sourced (tests): functions only ------------------------------------------------------------
if ($MyInvocation.InvocationName -eq ".") { return }

if (-not $Msi) { Say "Usage: -Msi <path.msi>"; exit 2 }
if (-not (Test-Path -LiteralPath $Msi)) { Say "MSI not found: $Msi"; exit 2 }
$Msi = (Resolve-Path -LiteralPath $Msi).Path
$MsiLog = [IO.Path]::ChangeExtension($Log, ".msi.log")
$exe = Join-Path $env:ProgramFiles "VeraCrypt\VeraCrypt.exe"
if ((Test-Path -LiteralPath $exe) -and -not $AllowInstalled) { Say "VeraCrypt already installed: $exe"; exit 0 }

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$admin = ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin -and -not ($AllowInstalled -and $NoElevate)) {      # test only: maintenance UI needs no admin
    if ($NoElevate) { Say "Not elevated and -NoElevate given; cannot drive an elevated wizard."; exit 1 }
    Say "Requesting elevation (UAC) ..."
    $argv = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"",
              "-Msi", "`"$Msi`"", "-TimeoutSec", $TimeoutSec, "-HardCapSec", $HardCapSec, "-Log", "`"$Log`"",
              "-StepDelayMs", $StepDelayMs, "-NoElevate")
    if ($ForceUidFallback) { $argv += "-ForceUidFallback" }
    if ($ChaosX) { $argv += "-ChaosX" }
    if ($KeepVendorPrompts) { $argv += "-KeepVendorPrompts" }
    if ($HiddenDesktop) { $argv += "-HiddenDesktop" }
    if ($AllowInstalled) { $argv += "-AllowInstalled" }
    if ($StuckDir) { $argv += @("-StuckDir", "`"$StuckDir`"") }
    $argv += @("-UnknownStuckSec", $UnknownStuckSec)
    try {
        $p = Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -ArgumentList $argv -Wait -PassThru
    } catch {
        Say "UAC was declined or could not be shown: $($_.Exception.Message)"; exit 1
    }
    exit $p.ExitCode
}

if ($HiddenDesktop -and -not $OnHiddenDesktop) {
    $hc = Run-OnHiddenDesktop
    Say ("hidden desktop run ended: exit code [{0}] ({1})" -f ($hc -join ","), $(if ($null -ne $hc) { $hc.GetType().Name } else { "null" }))
    if ($null -ne $hc) { exit $hc }
    Say "could not create the hidden desktop -- running on this screen instead"
}
if (-not $StuckDir) { $StuckDir = Join-Path ([IO.Path]::GetTempPath()) ("syncnote_veracrypt_stuck_" + (Get-Date -Format "yyyyMMdd_HHmmss")) }
$UidReady = ((Get-FileHash -LiteralPath $Msi -Algorithm SHA256).Hash.ToLower() -eq $UidTable.sha256)
if (-not $UidReady) { Say "control-id fallback OFF: this MSI is not the one the id table was measured on (refresh `$UidTable)" }
$msiArgs = @("/i", "`"$Msi`"", "/norestart", "/l*v", "`"$MsiLog`"")
$mst = $null
if (-not $KeepVendorPrompts) {
    try {
        $mst = @(New-QuietVendorTransform $Msi ([IO.Path]::ChangeExtension($Log, ".quiet.mst")))[-1]
    } catch { Say "could not build the quiet-vendor transform (prompts may appear): $($_.Exception.Message)" }
    if ($mst) {
        $msiArgs += "TRANSFORMS=`"$mst`""
        Say "VeraCrypt's own post-install questions (SYSTEM windows we cannot press) switched off via transform"
    }
}
Say "Launching the MSI wizard (full UI): $Msi"
$started = Get-Date
$proc = Start-Process msiexec.exe -PassThru -ArgumentList $msiArgs

$retries = @{}
$lastAct = [datetime]::MinValue
$reported = @{}
$sig = ""
$idleSince = Get-Date
$hardEnd = (Get-Date).AddSeconds($HardCapSec)
$seen = $false
$lastErr = ""
$stuck = ""
$unknownSince = @{}
while (-not $proc.HasExited) {
    if ((Get-Date) -gt $hardEnd) { $stuck = "hard time cap ($HardCapSec s) reached"; Say $stuck; break }
    if (((Get-Date) - $idleSince).TotalSeconds -gt $TimeoutSec) { $stuck = "no change on screen for $TimeoutSec s"; Say $stuck; break }
    $old = @($unknownSince.Keys | Where-Object { ((Get-Date) - $unknownSince[$_]).TotalSeconds -gt $UnknownStuckSec })
    if ($old.Count) { $stuck = "a window with nothing safe to press stayed $UnknownStuckSec s: $($old[0])"; Say $stuck; break }
    # our msiexec + any msiexec started after it (custom-action hosts may own popups)
    $procs = @($proc) + @(Get-Process msiexec -ErrorAction SilentlyContinue |
                          Where-Object { $_.Id -ne $proc.Id -and $_.StartTime -ge $started.AddSeconds(-2) })
    # 400 ms between UIA ticks, in 25 ms slices running the fast Win32 pass (every page and popup)
    $sliceEnd = (Get-Date).AddMilliseconds(400)
    while ((Get-Date) -lt $sliceEnd -and -not $proc.HasExited) {
        try {
            $r = Fast-Pass $procs $retries $proc
            if ($r) {
                Say "$r (fast)"
                $lastAct = Get-Date; $idleSince = Get-Date
                if (-not $seen) { $seen = $true }
                continue                                       # next page usually shows within ms
            }
        } catch {
            $msg = $_.Exception.Message
            if ($msg -ne $lastErr) { Say "fast pass error (will retry): $msg"; $lastErr = $msg }
        }
        Start-Sleep -Milliseconds 25
    }
    if ($proc.HasExited) { break }
    $uiaMayAct = (((Get-Date) - $lastAct).TotalMilliseconds -gt 2000)    # backup only
    try {
        $wins = @()
        foreach ($win in (Setup-Windows $procs)) {
            $h = Hwnd $win
            $wins += @{ win = $win; ctl = (Controls $win); enabled = ($h -eq [IntPtr]::Zero -or $Win32::IsWindowEnabled($h)) }
        }
        # Idle = nothing on ANY setup window changed (a popup + the wizard together form one signature).
        $now = ($wins | ForEach-Object { "$($_.win.Current.Name)|$($_.ctl.text)" }) -join " || "
        if ($now -ne $sig) { $sig = $now; $idleSince = Get-Date }
        $stillUnknown = @{}
        if (-not $seen -and $wins.Count) { Say "wizard window: '$($wins[0].win.Current.Name)'"; $seen = $true }
        foreach ($w0 in $wins) {
            if (-not $w0.enabled) { continue }      # blocked by a modal popup -- handle the popup first
            if (-not $uiaMayAct) { break }          # the fast pass is acting -- never two actors on one page
            $d = if ($ForceUidFallback) { $null } else { Decide $w0.ctl $retries }
            if (-not $d) {
                # Name search found nothing to do -> fall back to the controls' real ids (code-based).
                $dh = Hwnd $w0.win
                $u = Decide-ByUid $dh
                if ($u) {
                    if ($StepDelayMs -gt 0) {
                        Say "  -> name search found nothing; by control id: $($u.kind) id=$($u.id) [$($u.name)] in $([Math]::Round($StepDelayMs / 1000, 1)) s"
                        Start-Sleep -Milliseconds $StepDelayMs
                    }
                    $how = Act-ById $dh $u $proc
                    if ($how) { Say "$($u.kind) id=$($u.id) [$($u.name)] -> $how" }
                    else { Say "$($u.kind) id=$($u.id) [$($u.name)] did not take effect (will retry)" }
                    break
                }
                if ($w0.ctl.map.Count -and -not $reported.ContainsKey($w0.ctl.text)) {
                    $reported[$w0.ctl.text] = 1
                    Say "window with nothing safe to press (left alone): '$($w0.win.Current.Name)' :: $($w0.ctl.text)"
                }
                if ($w0.ctl.map.Count) {
                    $k = $w0.ctl.text
                    $stillUnknown[$k] = if ($unknownSince.ContainsKey($k)) { $unknownSince[$k] } else { Get-Date }
                }
                continue
            }
            $el = $w0.ctl.map[$d.name]
            if ($StepDelayMs -gt 0) {
                Say "page: $($w0.ctl.text.Substring(0, [Math]::Min(110, $w0.ctl.text.Length)))"
                Say "  -> next action: $($d.kind) [$($d.name)] in $([Math]::Round($StepDelayMs / 1000, 1)) s"
                Start-Sleep -Milliseconds $StepDelayMs
            }
            $how = if ($d.kind -eq "check") { Check-Box $el } else { Press $el $d.name $proc }
            if ($how) { Say "$($d.kind) [$($d.name)] -> $how" }
            else { Say "$($d.kind) [$($d.name)] did not take effect (will retry)" }
            break                                    # one action per tick; the page changes after it
        }
        if ($uiaMayAct) { $unknownSince = $stillUnknown }      # only windows still unknown keep their clock
    } catch {
        $msg = $_.Exception.Message
        if ($msg -ne $lastErr) { Say "tick error (will retry): $msg"; $lastErr = $msg }
    }
}

$forced = $false
if (-not $proc.HasExited) {
    if (Install-Confirmed $exe $MsiLog) {
        # Installed and committed, but the last page will not close: WM_CLOSE, then end the UI process.
        # WM_CLOSE = the X button: only to a page that shows Finish (elsewhere X can END the install --
        # WaitForCostingDlg, MsiRMFilesInUse; see the X survey above).
        foreach ($top in [SyncNote.Wiz]::TopWindows([uint32]$proc.Id)) {
            if ((Controls-Win32 $top).map.ContainsKey("finish") -or
                ($UidReady -and $Win32::GetDlgItem($top, $UidTable.finish) -ne [IntPtr]::Zero)) {
                [void]$Win32::PostMessage($top, $WM_CLOSE, [IntPtr]::Zero, [IntPtr]::Zero)
            }
        }
        if (-not $proc.WaitForExit(5000)) { try { $proc.Kill(); $forced = $true } catch { } }
        Say "installed, but the last page had to be closed by force (WM_CLOSE / end process)"
    } else {
        # STUCK (user decision 2026-12-15): screenshot every setup window + text -> close the setup we
        # started -> exit 5; the Python side uploads them and opens a GitHub issue.
        $why = if ($stuck) { $stuck } else { "setup still open, install not confirmed" }
        $n = Save-Stuck $procs $StuckDir $why
        Say "STUCK: $why -- saved $n window screenshot(s) + text to $StuckDir"
        try { $proc.Kill(); [void]$proc.WaitForExit(10000) } catch { }
        Say "closed the setup window (Windows Installer rolls back anything half done)"
        Say "STUCK_DIR=$StuckDir"
        exit 5
    }
}
$code = if ($proc.HasExited) { $proc.ExitCode } else { "running" }
if (-not $seen) { Say "No wizard window appeared for msiexec pid $($proc.Id)." }

if (Test-Path -LiteralPath $exe) {
    Say "Installed via the wizard (msiexec exit $code)."
    try {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "vault_reaper_task.ps1") -NoElevate | Out-Null
        Say "VaultReaper task registered (exit $LASTEXITCODE)."
    } catch { Say "VaultReaper task not registered: $($_.Exception.Message)" }
    if ($forced) { exit 4 }
    exit 0
}
Say "VeraCrypt was NOT installed (msiexec exit $code). MSI log: $MsiLog"
exit 1
