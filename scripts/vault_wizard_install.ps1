# Install VeraCrypt by opening the REAL MSI setup wizard and driving it with Windows UI Automation.
#
# User decision (2026-12-13): no `msiexec /qn`. The script shows the actual "VeraCrypt <ver> Setup"
# window and clicks through it itself: Next -> [x] I accept -> Next -> Next -> Install -> Finish.
#
# Control names come from the MSI's own Dialog/Control tables (WixUI_InstallDir, ProductLanguage 1033):
#   WelcomeDlg                        Next
#   LicenseAgreementDlg               CheckBox "I accept the terms in the License Agreement", Next
#   InstallDirAndOptionalShortcutsDlg Next   (options left at the MSI defaults)
#   VerifyReadyDlg                    Install (two buttons share the name; only one is visible)
#   ProgressDlg                       (wait)
#   ExitDialog / FatalError / UserExit Finish
#   MsiRMFilesInUse                   OK (default option: close the apps and restart them)
# "&" accelerators are stripped before matching. Cancel/Back/Remove/Repair/Change are never clicked.
#
# Elevation: UIPI blocks a non-elevated process from clicking an elevated window, so the whole
# script runs elevated (one UAC approval -- the secure desktop itself cannot be automated). If not
# admin, it relaunches itself with -Verb RunAs and returns the child's exit code.
#
# Exit codes: 0 installed (VeraCrypt.exe present), 1 not installed, 2 bad arguments.
#
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\vault_wizard_install.ps1 -Msi <path.msi>

param(
    [Parameter(Mandatory = $true)][string]$Msi,
    [int]$TimeoutSec = 600,
    [string]$Log = "",
    [switch]$NoElevate
)

$ErrorActionPreference = "Stop"
if (-not $Log) { $Log = Join-Path ([IO.Path]::GetTempPath()) "syncnote_veracrypt_wizard.log" }
$MsiLog = [IO.Path]::ChangeExtension($Log, ".msi.log")

function Say([string]$m) {
    $line = "{0:HH:mm:ss} {1}" -f (Get-Date), $m
    Write-Host $line
    try { Add-Content -LiteralPath $Log -Value $line -Encoding UTF8 } catch { }
}

if (-not (Test-Path -LiteralPath $Msi)) { Say "MSI not found: $Msi"; exit 2 }
$Msi = (Resolve-Path -LiteralPath $Msi).Path

$exe = Join-Path $env:ProgramFiles "VeraCrypt\VeraCrypt.exe"
if (Test-Path -LiteralPath $exe) { Say "VeraCrypt already installed: $exe"; exit 0 }

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$admin = ([Security.Principal.WindowsPrincipal]$id).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    if ($NoElevate) { Say "Not elevated and -NoElevate given; cannot drive an elevated wizard."; exit 1 }
    Say "Requesting elevation (UAC) ..."
    $argv = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"",
              "-Msi", "`"$Msi`"", "-TimeoutSec", $TimeoutSec, "-Log", "`"$Log`"", "-NoElevate")
    try {
        $p = Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -ArgumentList $argv -Wait -PassThru
    } catch {
        Say "UAC was declined or could not be shown: $($_.Exception.Message)"; exit 1
    }
    exit $p.ExitCode
}

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$AE  = [System.Windows.Automation.AutomationElement]
$Scope = [System.Windows.Automation.TreeScope]

function Norm([string]$s) { if ($null -eq $s) { return "" } ($s -replace "&", "").Trim().ToLowerInvariant() }

# MSI dialogs are plain Win32 "Button" windows, but UIA often reports them as ControlType.Pane
# (seen on the real wizard), so match by NAME only and click with whatever the control supports:
# InvokePattern -> TogglePattern -> Win32 BM_CLICK on its window handle. Checkbox state comes from
# TogglePattern if present, else BM_GETCHECK.
Add-Type -Namespace SyncNote -Name Win32 -MemberDefinition @"
[DllImport("user32.dll")] public static extern System.IntPtr SendMessage(System.IntPtr h, int msg, System.IntPtr w, System.IntPtr l);
"@
$BM_GETCHECK = 0x00F0
$BM_CLICK    = 0x00F5

function Find-Control($Win, [string]$Name) {
    # Visible + enabled element whose name (accelerator stripped) equals $Name.
    foreach ($el in $Win.FindAll($Scope::Descendants, [System.Windows.Automation.Condition]::TrueCondition)) {
        try {
            $c = $el.Current
            if ((Norm $c.Name) -eq (Norm $Name) -and $c.IsEnabled -and -not $c.IsOffscreen) { return $el }
        } catch { }
    }
    return $null
}

function Get-Pattern($el, $Pattern) {
    $o = $null
    if ($el.TryGetCurrentPattern($Pattern, [ref]$o)) { return $o }
    return $null
}

function Click-Element($el) {
    $inv = Get-Pattern $el ([System.Windows.Automation.InvokePattern]::Pattern)
    if ($inv) { $inv.Invoke(); return "invoke" }
    $tog = Get-Pattern $el ([System.Windows.Automation.TogglePattern]::Pattern)
    if ($tog) { $tog.Toggle(); return "toggle" }
    $h = [IntPtr]$el.Current.NativeWindowHandle
    if ($h -ne [IntPtr]::Zero) { [void][SyncNote.Win32]::SendMessage($h, $BM_CLICK, [IntPtr]::Zero, [IntPtr]::Zero); return "bm_click" }
    throw "no way to click '$($el.Current.Name)'"
}

function Is-Checked($el) {
    $tog = Get-Pattern $el ([System.Windows.Automation.TogglePattern]::Pattern)
    if ($tog) { return $tog.Current.ToggleState -eq [System.Windows.Automation.ToggleState]::On }
    $h = [IntPtr]$el.Current.NativeWindowHandle
    if ($h -ne [IntPtr]::Zero) { return ([SyncNote.Win32]::SendMessage($h, $BM_GETCHECK, [IntPtr]::Zero, [IntPtr]::Zero)).ToInt64() -eq 1 }
    return $false
}

function Invoke-Button($Win, [string]$Name) {
    $el = Find-Control $Win $Name
    if (-not $el) { return $false }
    $how = Click-Element $el
    Say "clicked [$Name] ($how)"
    return $true
}

function Ensure-Checked($Win, [string]$Name) {
    # Returns $true only when it changed the state (so the caller waits a beat before Next).
    $el = Find-Control $Win $Name
    if (-not $el) { return $false }
    if (Is-Checked $el) { return $false }
    $how = Click-Element $el
    Say "checked [$Name] ($how)"
    return $true
}

function Wizard-Windows([int]$ProcId) {
    $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $ProcId)
    return $AE::RootElement.FindAll($Scope::Children, $cond)
}

Say "Launching the MSI wizard (full UI): $Msi"
$proc = Start-Process msiexec.exe -PassThru -ArgumentList @(
    "/i", "`"$Msi`"", "/norestart", "/l*v", "`"$MsiLog`"")

$License = "I accept the terms in the License Agreement"
$deadline = (Get-Date).AddSeconds($TimeoutSec)
$finished = $false
$seen = $false
$lastErr = ""
while (-not $proc.HasExited -and (Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    foreach ($win in (Wizard-Windows $proc.Id)) {
        try {
            if (-not $seen) { Say "wizard window: '$($win.Current.Name)'"; $seen = $true }
            # One action per tick, highest priority first; the page changes after each click.
            if (Invoke-Button $win "Finish")  { $finished = $true; break }
            if (Invoke-Button $win "Install") { break }
            if (Ensure-Checked $win $License) { Start-Sleep -Milliseconds 300; break }
            if (Invoke-Button $win "Next")    { break }
            if (Invoke-Button $win "OK")      { break }   # MsiRMFilesInUse / info boxes
        } catch {
            # Usually the page was replaced while we looked at it -- look again next tick.
            $msg = $_.Exception.Message
            if ($msg -ne $lastErr) { Say "tick error (will retry): $msg"; $lastErr = $msg }
        }
    }
    if ($finished) { break }
}

if (-not $proc.HasExited) {
    if (-not $proc.WaitForExit(30000)) { Say "msiexec still running after the wizard; leaving it." }
}
$code = if ($proc.HasExited) { $proc.ExitCode } else { "running" }
if (-not $seen) { Say "No wizard window appeared for msiexec pid $($proc.Id)." }

if (Test-Path -LiteralPath $exe) {
    Say "Installed via the wizard (msiexec exit $code)."
    # Already elevated here: also register the SYSTEM task that kills orphaned VeraCrypt
    # error dialogs (no second UAC). Failure does not undo the install.
    try {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "vault_reaper_task.ps1") -NoElevate | Out-Null
        Say "VaultReaper task registered (exit $LASTEXITCODE)."
    } catch { Say "VaultReaper task not registered: $($_.Exception.Message)" }
    exit 0
}
Say "VeraCrypt was NOT installed (msiexec exit $code). MSI log: $MsiLog"
exit 1
