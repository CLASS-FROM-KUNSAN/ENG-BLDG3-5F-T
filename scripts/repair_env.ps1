# =====================================================================
#  repair_env.ps1 - Self-heal the Python environment.
#
#  THE PROBLEM this fixes: the .venv is built FROM a Python interpreter. If that
#  interpreter is the system Python and someone uninstalls it, the .venv can no
#  longer start (its base is gone) and _find_python.bat falls back to the bundled
#  runtime (.python) - which has NO dependencies installed, so "python -m syncnote"
#  fails with ModuleNotFoundError. This is exactly the "Python got deleted" case.
#
#  THE RECOVERY (normalization) done here, idempotently and serialized:
#    0) if the .venv already runs AND imports a core dependency -> nothing to do.
#    1) make sure the bundled runtime (.python) exists (bootstrap_python.ps1).
#    2) rebuild .venv FROM the bundled runtime (so it no longer depends on any
#       system Python - survives the system Python being removed).
#    3) reinstall requirements.txt into the rebuilt .venv.
#
#  Writing .venv under C:\Program Files needs elevation; the logon recorder tasks
#  run Limited (register_tasks.ps1), so when the repo is not writable this script
#  self-elevates once via UAC (same pattern as tasks.register / vbcable_fetch).
#  A global mutex serializes concurrent callers (all the logon tasks fire at once)
#  so the heavy rebuild happens once; the others wait and then see a healthy .venv.
#
#  Invoked by _common.bat ONLY when _find_python did not land on the .venv (i.e. the
#  venv was unusable) and a bundled runtime exists. ASCII only (no BOM needed).
# =====================================================================
[CmdletBinding()]
param([Parameter(Mandatory = $true)][string]$Repo)

$ErrorActionPreference = 'Continue'

$scripts = $PSScriptRoot
$bundled = Join-Path $Repo '.python\python\python.exe'
$venvDir = Join-Path $Repo '.venv'
$venvPy  = Join-Path $venvDir 'Scripts\python.exe'
$reqs    = Join-Path $Repo 'requirements.txt'
$canary  = 'requests'                     # a core dependency; present once deps are installed

function Say($m) { Write-Output ('[repair-env] ' + $m) }

function Test-VenvHealthy {
    if (-not (Test-Path $venvPy)) { return $false }
    & $venvPy -c ('import ' + $canary) 2>$null
    return ($LASTEXITCODE -eq 0)
}

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole(
        [Security.Principal.WindowsBuiltinRole]::Administrator)
}

function Test-RepoWritable {
    try {
        $t = Join-Path $Repo ('.wtest-' + [Guid]::NewGuid().ToString('N'))
        New-Item -ItemType File -Path $t -ErrorAction Stop | Out-Null
        Remove-Item $t -Force -ErrorAction SilentlyContinue
        return $true
    } catch { return $false }
}

# 0) Fast path: already healthy -> nothing to do (this is the common case).
if (Test-VenvHealthy) { Say 'venv healthy; nothing to do'; exit 0 }

# Need to repair. If we cannot write the repo (Program Files) and are not elevated,
# re-run this very script elevated once and let that copy do the work.
if (-not (Test-RepoWritable) -and -not (Test-Admin)) {
    Say 'repo not writable - requesting administrator rights (UAC) to rebuild the venv ...'
    $self = Join-Path $scripts 'repair_env.ps1'
    $args = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $self, '-Repo', $Repo)
    try {
        $p = Start-Process powershell -Verb RunAs -Wait -PassThru -WindowStyle Hidden -ArgumentList $args
        Say ('elevated repair exit = ' + $p.ExitCode)
        exit $p.ExitCode
    } catch {
        Say ('could not elevate: ' + $_.Exception.Message)
        exit 1
    }
}

# Serialize: all logon tasks may call this at once; only one rebuild should run.
$mutex = New-Object System.Threading.Mutex($false, 'Global\syncnote-repair-env')
$owned = $false
try { $owned = $mutex.WaitOne([TimeSpan]::FromMinutes(10)) }
catch [System.Threading.AbandonedMutexException] { $owned = $true }  # previous holder died; we own it

try {
    # Another caller may have finished the repair while we waited.
    if (Test-VenvHealthy) { Say 'venv repaired by another run; done'; exit 0 }

    # 1) Make sure the bundled runtime exists (it is what we rebuild from).
    if (-not (Test-Path $bundled)) {
        Say 'bundled runtime missing; provisioning it (bootstrap_python.ps1) ...'
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $scripts 'bootstrap_python.ps1') -Repo $Repo
        if (-not (Test-Path $bundled)) { Say 'could not provision bundled runtime - cannot repair'; exit 2 }
    }

    # 2) Rebuild .venv FROM the bundled runtime (move the broken one aside, do not delete).
    # First clear any previously set-aside broken venvs so repeated repairs do not pile up
    # .venv.broken-* folders (idempotent normalization).
    Get-ChildItem -Path $Repo -Directory -Filter '.venv.broken-*' -ErrorAction SilentlyContinue |
        ForEach-Object { Remove-Item $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    if (Test-Path $venvDir) {
        $bak = Join-Path $Repo ('.venv.broken-' + (Get-Date -Format 'yyyyMMddHHmmss'))
        Say ('moving unusable .venv aside -> ' + $bak)
        try { Move-Item $venvDir $bak -ErrorAction Stop } catch { Remove-Item $venvDir -Recurse -Force -ErrorAction SilentlyContinue }
    }
    Say 'creating .venv from the bundled runtime ...'
    & $bundled -m venv $venvDir
    if (-not (Test-Path $venvPy)) { Say 'venv creation failed' ; exit 3 }

    # 3) Reinstall dependencies into the rebuilt venv.
    Say 'installing requirements.txt into the rebuilt venv (this can take a few minutes) ...'
    & $venvPy -m pip install --upgrade pip --quiet
    & $venvPy -m pip install -r $reqs
    if ($LASTEXITCODE -ne 0) { Say ('pip install failed (exit ' + $LASTEXITCODE + ')') ; exit 4 }

    if (Test-VenvHealthy) { Say 'venv rebuilt and healthy'; exit 0 }
    Say 'venv rebuilt but still not healthy'; exit 5
}
finally {
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
