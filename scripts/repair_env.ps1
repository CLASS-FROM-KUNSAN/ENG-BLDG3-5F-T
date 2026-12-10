# =====================================================================
#  repair_env.ps1 - Self-heal the Python environment, WITHOUT admin/UAC.
#
#  THE PROBLEM this fixes: the .venv is built FROM a Python interpreter. If that
#  interpreter is the system Python and someone uninstalls it, the repo .venv can no
#  longer start (its base is gone) and "python -m syncnote" fails. This is exactly the
#  "Python got deleted" case.
#
#  WHY A USER-WRITABLE RECOVERY: the repo is often under C:\Program Files and the logon
#  recorder tasks run Limited (register_tasks.ps1), so they cannot write the repo without
#  elevation - and a UAC prompt on an unattended classroom PC is never answered. So the
#  recovery runtime+venv are rebuilt under a USER-WRITABLE location
#  (%LOCALAPPDATA%\sync-note\runtime), exactly like git_fetch does for tools\git. No admin,
#  no UAC, no prompt. _find_python.bat looks here after the repo .venv/.python, so the
#  rebuilt venv is picked up automatically on the next launch.
#
#  THE RECOVERY (normalization), idempotent and serialized by a global mutex:
#    0) if the recovery venv already runs AND imports a core dependency -> nothing to do.
#    1) pick a bundled runtime to build FROM: the repo .python if present, else the user
#       .python, else provision one into the user location (bootstrap_python.ps1 -Dest).
#    2) (re)build the recovery venv from that bundled runtime (user-writable).
#    3) reinstall requirements.txt into it.
#
#  Invoked by _common.bat when _find_python did not land on a usable .venv. ASCII only.
# =====================================================================
[CmdletBinding()]
param([Parameter(Mandatory = $true)][string]$Repo)

$ErrorActionPreference = 'Continue'

$scripts  = $PSScriptRoot
# USER-WRITABLE recovery location (no admin needed). Matches _find_python.bat's fallback.
$userRoot = Join-Path $env:LOCALAPPDATA 'sync-note\runtime'
$venvDir  = Join-Path $userRoot '.venv'
$venvPy   = Join-Path $venvDir 'Scripts\python.exe'
$reqs     = Join-Path $Repo 'requirements.txt'
$canary   = 'requests'                     # a core dependency; present once deps are installed
$repoVenvPy = Join-Path $Repo '.venv\Scripts\python.exe'
# Interpreters we may rebuild the venv FROM (prefer an existing one; provision only if none).
$repoBundled = Join-Path $Repo '.python\python\python.exe'
$userBundled = Join-Path $userRoot '.python\python\python.exe'

function Say($m) { Write-Output ('[repair-env] ' + $m) }

function Test-VenvHealthy {
    # The environment is OK if EITHER venv _find_python would use runs and has deps: the
    # repo .venv (normal) or the user-writable recovery .venv. So when the repo venv works
    # this is a true no-op and we never rebuild the recovery venv needlessly.
    foreach ($p in @($repoVenvPy, $venvPy)) {
        if (Test-Path $p) {
            & $p -c ('import ' + $canary) 2>$null
            if ($LASTEXITCODE -eq 0) { return $true }
        }
    }
    return $false
}

# 0) Fast path: the recovery venv already works -> nothing to do (the common case).
if (Test-VenvHealthy) { Say 'recovery venv healthy; nothing to do'; exit 0 }

# Serialize: all logon tasks may call this at once; only one rebuild should run.
$mutex = New-Object System.Threading.Mutex($false, 'Global\syncnote-repair-env')
$owned = $false
try { $owned = $mutex.WaitOne([TimeSpan]::FromMinutes(10)) }
catch [System.Threading.AbandonedMutexException] { $owned = $true }  # previous holder died; we own it

try {
    # Another caller may have finished the repair while we waited.
    if (Test-VenvHealthy) { Say 'recovery venv repaired by another run; done'; exit 0 }
    New-Item -ItemType Directory -Path $userRoot -Force -ErrorAction SilentlyContinue | Out-Null

    # 1) Pick a bundled runtime to build FROM. No admin: provision into the user location.
    $bundled = $null
    if (Test-Path $repoBundled) { $bundled = $repoBundled }
    elseif (Test-Path $userBundled) { $bundled = $userBundled }
    else {
        Say 'provisioning a bundled runtime into the user location (no admin) ...'
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $scripts 'bootstrap_python.ps1') -Repo $Repo -Dest $userRoot
        if (Test-Path $userBundled) { $bundled = $userBundled }
    }
    if (-not $bundled) { Say 'no bundled runtime available - cannot repair'; exit 2 }

    # 2) (Re)build the recovery venv from the bundled runtime (user-writable; no admin).
    # Clear any previously set-aside broken venvs so repeated repairs do not pile up.
    Get-ChildItem -Path $userRoot -Directory -Filter '.venv.broken-*' -ErrorAction SilentlyContinue |
        ForEach-Object { Remove-Item $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    if (Test-Path $venvDir) {
        $bak = Join-Path $userRoot ('.venv.broken-' + (Get-Date -Format 'yyyyMMddHHmmss'))
        Say ('moving unusable recovery venv aside -> ' + $bak)
        try { Move-Item $venvDir $bak -ErrorAction Stop } catch { Remove-Item $venvDir -Recurse -Force -ErrorAction SilentlyContinue }
    }
    Say ('creating the recovery venv from the bundled runtime -> ' + $venvDir)
    & $bundled -m venv $venvDir
    if (-not (Test-Path $venvPy)) { Say 'venv creation failed'; exit 3 }

    # 3) Reinstall dependencies into the rebuilt venv.
    Say 'installing requirements.txt into the recovery venv (this can take a few minutes) ...'
    & $venvPy -m pip install --upgrade pip --quiet
    & $venvPy -m pip install -r $reqs
    if ($LASTEXITCODE -ne 0) { Say ('pip install failed (exit ' + $LASTEXITCODE + ')'); exit 4 }

    # 3b) half-installed post-check, in two complementary stages. ASCII comments only
    # (this .ps1 is pinned by tests to pure ASCII).
    $env:PYTHONPATH = Join-Path $Repo 'src'

    # 3b-1) DEEP: compare every distribution against its dist-info/RECORD manifest and
    # reinstall the damaged ones AT THEIR PINNED VERSION. This catches damage that an
    # import probe cannot see, because only files INSIDE a package went missing:
    # 'import PySide6' succeeds while PySide6.QtCore is gone; 'import pip' succeeds while
    # pip._vendor is gone (which kills pip itself, so pkg_audit rebuilds pip from the
    # stdlib ensurepip wheel first - no download needed). Scope is the requirements
    # transitive closure, so an unattended PC never pulls the multi-GB ML wheels.
    # It defers silently while a live recording holds a lock.
    Say 'auditing installed packages against their RECORD manifests (deep, pinned repair) ...'
    & $venvPy -m syncnote.pkg_audit --heal --scope project

    # 3b-2) IMPORT: files can all be present and the package still not load (ABI/DLL
    # mismatch). So keep the import canary after the file-level audit.
    Say 'verifying critical packages import (and force-reinstalling any half-installed) ...'
    & $venvPy -m syncnote.pkg_verify --heal

    if (Test-VenvHealthy) { Say 'recovery venv rebuilt and healthy'; exit 0 }
    Say 'venv rebuilt but still not healthy'; exit 5
}
finally {
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
