#requires -Version 5.1
<#
====================================================================
 ResticDriveBackup.ps1
 USB / 외장 HDD·SSD 자동 감지 -> Restic 저장소로 백업
 (기존 AutoDriveBackup.ps1 의 robocopy + git 계층을 Restic 으로 교체)

 [Restic 을 쓰는 이유]
   - 청크 단위 중복 제거: USB 여러 개에 같은 파일이 있어도 한 번만 저장
   - 스냅샷마다 전체 파일 목록/해시 보관 -> manifest.json, 자체 검증 로직 불필요
   - forget --prune 으로 보존 정책 적용 -> 무한 증가 문제 해소
   - 저장소 전체 암호화

 [Git 대비 잃는 것 — 반드시 인지할 것]
   - 백업본을 탐색기로 직접 열 수 없음. restore / mount 를 거쳐야 함
   - ★ 비밀번호를 잃으면 백업 전체가 영구 복구 불가 ★

 [폴더 구조]
   C:\DriveBackup\
     restic\            <- Restic 저장소 (불투명. 직접 건드리지 말 것)
     _meta\
       watcher.log      <- 실행 로그
       maintain.stamp   <- 마지막 유지보수(forget/prune/check) 시각
       volumes.json     <- 볼륨키 -> 라벨/문자/최근백업 조회용 인덱스

 [모드]
   Scan       드라이브별 백업 대상 여부와 사유 표시 (아무것도 바꾸지 않음)
   Init       Restic 저장소 최초 생성 + 비밀번호 발급
   BackupNow  대상 드라이브 백업 (-Letter 생략 시 자동 감지된 전부)
   Snapshots  스냅샷 목록
   Verify     저장소 무결성 + 아직 백업 안 된 데이터량 (dry-run)
   Restore    스냅샷 복구
   Maintain   보존 정책 적용(forget --prune) + 무결성 검사
   Status     볼륨별 최근 백업 상태 요약

 [사용법]
   powershell -NoProfile -ExecutionPolicy Bypass -File ResticDriveBackup.ps1 -Mode Scan
   powershell -NoProfile -ExecutionPolicy Bypass -File ResticDriveBackup.ps1 -Mode Init
   powershell -NoProfile -ExecutionPolicy Bypass -File ResticDriveBackup.ps1 -Mode BackupNow
   powershell -NoProfile -ExecutionPolicy Bypass -File ResticDriveBackup.ps1 -Mode Verify -Letter E
   powershell -NoProfile -ExecutionPolicy Bypass -File ResticDriveBackup.ps1 -Mode Restore -SnapshotId a1b2c3d4 -RestoreTarget D:\복구
   powershell -NoProfile -ExecutionPolicy Bypass -File ResticDriveBackup.ps1 -Mode Maintain

 ※ 이 파일은 반드시 UTF-8 with BOM 으로 저장할 것.
   BOM 이 없으면 PowerShell 5.1 이 CP949 로 잘못 읽어 구문 오류가 난다.
====================================================================
#>
param(
    [ValidateSet('Scan','Init','BackupNow','Snapshots','Verify','Restore','Maintain','Status')]
    [string]$Mode = 'Scan',

    [string]$Letter,
    [string]$VolumeId,                        # VOL-XXXXXXXX (드라이브 미연결 상태에서 조회/복구할 때)
    [string]$SnapshotId,
    [string]$RestoreTarget,

    [string]$BackupRoot   = 'C:\DriveBackup',
    [string]$ResticRepo,                      # 기본값: <BackupRoot>\restic
    [string]$PasswordFile,                    # 기본값: <BackupRoot>\_meta\.restic-pass

    [string[]]$ExcludeDrives = @(),
    [switch]$IncludeSystemVolumes,
    [switch]$UseVss,                          # 잠긴 파일까지 백업(관리자 필요, 이동식에서는 실패할 수 있음)
    [switch]$NoSpaceCheck,
    [int]$FreeMarginGB = 10,

    # 보존 정책 (Maintain 모드)
    [int]$KeepLast = 3, [int]$KeepDaily = 7, [int]$KeepWeekly = 4, [int]$KeepMonthly = 12,
    [int]$MaintainEveryDays = 7,
    [switch]$CheckData                        # Verify/Maintain 시 실제 데이터 5% 재읽기(느림)
)

$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

if (-not $ResticRepo)   { $ResticRepo   = Join-Path $BackupRoot 'restic' }
$MetaRoot = Join-Path $BackupRoot '_meta'
if (-not $PasswordFile) { $PasswordFile = Join-Path $MetaRoot '.restic-pass' }

New-Item -ItemType Directory -Force -Path $MetaRoot | Out-Null
$WatcherLog  = Join-Path $MetaRoot 'watcher.log'
$VolumeIndex = Join-Path $MetaRoot 'volumes.json'
$StampFile   = Join-Path $MetaRoot 'maintain.stamp'

#--------------------------------------------------------------------
# 로그 (회전 포함 - 기존 스크립트의 무한 증가 문제 해결)
#--------------------------------------------------------------------
function Write-Log([string]$msg, [string]$tag = 'INFO') {
    $line = "{0:yyyy-MM-dd HH:mm:ss} [{1}] {2}" -f (Get-Date), $tag, $msg
    try {
        if ((Test-Path $WatcherLog) -and ((Get-Item $WatcherLog).Length -gt 2MB)) {
            Move-Item -LiteralPath $WatcherLog -Destination "$WatcherLog.1" -Force -ErrorAction SilentlyContinue
        }
        Add-Content -Path $WatcherLog -Value $line -Encoding UTF8
    } catch { }
    Write-Host $line
}

#--------------------------------------------------------------------
# restic 실행 준비
#--------------------------------------------------------------------
function Test-ResticAvailable {
    $c = Get-Command restic -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    $local = Join-Path $PSScriptRoot 'restic.exe'
    if (Test-Path $local) { return $local }
    return $null
}

$ResticExe = Test-ResticAvailable
if (-not $ResticExe) {
    Write-Log "restic 을 찾을 수 없습니다. 설치 후 다시 실행하세요." 'ERROR'
    Write-Host ""
    Write-Host "  winget install restic.restic"
    Write-Host "  또는 https://github.com/restic/restic/releases 에서 restic.exe 를 받아"
    Write-Host "  이 스크립트와 같은 폴더($PSScriptRoot)에 두세요."
    exit 1
}

function Initialize-ResticEnv {
    if (-not (Test-Path $PasswordFile)) { return $false }
    $env:RESTIC_REPOSITORY    = $ResticRepo
    $env:RESTIC_PASSWORD_FILE = $PasswordFile
    return $true
}

# restic 호출 래퍼. 종료코드를 그대로 돌려준다.
function Invoke-Restic {
    param([string[]]$ArgList, [switch]$Quiet)
    if ($Quiet) { $out = & $ResticExe @ArgList 2>&1 }
    else { & $ResticExe @ArgList 2>&1 | Tee-Object -Variable t | Out-Null; $out = $t }
    return [pscustomobject]@{ Code = $LASTEXITCODE; Output = $out }
}

#--------------------------------------------------------------------
# 드라이브 판별 (기존 스크립트에서 그대로 유지되는 부분)
#--------------------------------------------------------------------
$SystemTopDirs = @('Windows','Program Files','Program Files (x86)','ProgramData',
                   'PerfLogs','Boot','EFI','MSOCache','OneDriveTemp','Documents and Settings')

$ExcludeDirNames  = @('System Volume Information','$RECYCLE.BIN','FOUND.000','Recovery','Config.Msi','.Spotlight-V100','.Trashes')
$ExcludeFileNames = @('pagefile.sys','hiberfil.sys','swapfile.sys','DumpStack.log.tmp','desktop.ini','Thumbs.db','.DS_Store')

$RootDriveLetter = $null
$resolvedRoot = (Resolve-Path -LiteralPath $BackupRoot -ErrorAction SilentlyContinue).Path
if ([string]::IsNullOrWhiteSpace($resolvedRoot)) { $resolvedRoot = $BackupRoot }
$pathRoot = [System.IO.Path]::GetPathRoot($resolvedRoot)
if     ($pathRoot   -match '^([A-Za-z]):') { $RootDriveLetter = $Matches[1].ToUpper() }
elseif ($BackupRoot -match '^([A-Za-z]):') { $RootDriveLetter = $Matches[1].ToUpper() }
else { throw "BackupRoot('$BackupRoot')가 드라이브 문자 경로가 아닙니다." }

function Get-DriveInfo([string]$L) {
    $d = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='${L}:'" -ErrorAction SilentlyContinue
    [pscustomobject]@{
        Serial = $d.VolumeSerialNumber
        Label  = $d.VolumeName
        SizeGB = if ($d.Size) { [math]::Round($d.Size/1GB,1) } else { $null }
        UsedGB = if ($d.Size) { [math]::Round(($d.Size - $d.FreeSpace)/1GB,1) } else { $null }
    }
}

function ConvertTo-VolumeKey([string]$serial, [string]$L) {
    $s = ($serial -replace '[^0-9A-Za-z]', '').ToUpper()
    if ($s) { return "VOL-$s" }
    return "LTR-$($L.ToUpper())"
}

# 폴더 이름이 아니라 실제 시스템 파일 존재로 판정한다.
# 주의: Windows\System32\config\SYSTEM 은 ACL 로 막혀 비관리자에서 항상 False 가 되므로 쓰지 않는다.
function Test-SystemVolume([string]$L) {
    $root = "${L}:\"
    $reasons = @()
    foreach ($m in @('Windows\System32\ntoskrnl.exe','Windows\System32\winload.exe','Windows\explorer.exe')) {
        if (Test-Path -LiteralPath (Join-Path $root $m) -PathType Leaf) { $reasons += 'Windows 설치 볼륨'; break }
    }
    foreach ($m in @('bootmgr','Boot\BCD','EFI\Microsoft\Boot\BCD','ntldr')) {
        if (Test-Path -LiteralPath (Join-Path $root $m)) { $reasons += '부팅 파티션'; break }
    }
    foreach ($m in @('Recovery\WindowsRE\Winre.wim','sources\install.wim','sources\install.esd')) {
        if (Test-Path -LiteralPath (Join-Path $root $m) -PathType Leaf) { $reasons += '복구/설치 미디어'; break }
    }
    return @($reasons | Select-Object -Unique)
}

function Get-DriveCandidates {
    $sysDrive = ($env:SystemDrive).TrimEnd(':').ToUpper()
    $manual   = @($ExcludeDrives | ForEach-Object { $_.TrimEnd(':').ToUpper() })
    $out      = New-Object System.Collections.Generic.List[object]

    foreach ($d in (Get-CimInstance Win32_LogicalDisk -ErrorAction SilentlyContinue)) {
        if (-not $d.DeviceID) { continue }
        $L = $d.DeviceID.TrimEnd(':').ToUpper()
        $skip = $null; $sysHit = @()

        if     ($d.DriveType -eq 5)         { $skip = 'CD/DVD 드라이브' }
        elseif ($d.DriveType -eq 4)         { $skip = '네트워크 드라이브' }
        elseif ($d.DriveType -eq 6)         { $skip = 'RAM 디스크' }
        elseif ($d.DriveType -notin @(2,3)) { $skip = "지원하지 않는 DriveType($($d.DriveType))" }
        elseif (-not $d.Size)               { $skip = '미디어 없음/준비 안 됨' }
        elseif ($L -eq $RootDriveLetter)    { $skip = '백업 저장 드라이브' }
        elseif ($L -eq $sysDrive)           { $skip = '현재 부팅 OS 드라이브' }
        elseif ($manual -contains $L)       { $skip = '-ExcludeDrives 로 제외됨' }
        else {
            $sysHit = @(Test-SystemVolume $L)
            if ($sysHit.Count -and -not $IncludeSystemVolumes) { $skip = ($sysHit -join ' / ') }
        }

        $out.Add([pscustomobject]@{
            Letter = $L
            Label  = $d.VolumeName
            Serial = $d.VolumeSerialNumber
            Type   = switch ($d.DriveType) { 2 {'이동식'} 3 {'고정식'} 4 {'네트워크'} 5 {'CD/DVD'} 6 {'RAM'} default {"기타($($d.DriveType))"} }
            UsedGB = if ($d.Size) { [math]::Round(($d.Size - $d.FreeSpace)/1GB,1) } else { $null }
            SizeGB = if ($d.Size) { [math]::Round($d.Size/1GB,1) } else { $null }
            Backup = [bool](-not $skip)
            Reason = if ($skip) { $skip } else { '백업 대상' }
        })
    }
    return $out
}

function Get-TargetDrives {
    # (빈 파이프라인).Letter 는 $null 이 되고 @($null).Count 는 1 이 되므로 반드시 ForEach-Object 로 푼다
    @(Get-DriveCandidates | Where-Object Backup | ForEach-Object { $_.Letter } |
        Where-Object { $_ -match '^[A-Za-z]$' })
}

function Show-Scan {
    Write-Host "`n===== 드라이브 스캔 결과 ====="
    Get-DriveCandidates |
        Select-Object @{n='드라이브';e={"$($_.Letter):"}}, @{n='라벨';e={$_.Label}}, @{n='종류';e={$_.Type}},
                      @{n='볼륨키';e={ if ($_.Serial) { ConvertTo-VolumeKey $_.Serial $_.Letter } else { '-' } }},
                      @{n='사용/전체GB';e={ if ($_.SizeGB) { "$($_.UsedGB)/$($_.SizeGB)" } else { '-' } }},
                      @{n='백업';e={ if ($_.Backup) { 'O' } else { 'X' } }}, @{n='사유';e={$_.Reason}} |
        Format-Table -AutoSize
    Write-Host "  (시스템 볼륨 강제 포함: -IncludeSystemVolumes / 특정 드라이브 제외: -ExcludeDrives E,F)`n"
}

#--------------------------------------------------------------------
# 볼륨 인덱스 (볼륨키 -> 라벨/문자/최근 백업. 사람이 읽기 위한 용도)
#--------------------------------------------------------------------
function Read-VolumeIndex {
    if (-not (Test-Path $VolumeIndex)) { return @{} }
    try {
        $o = Get-Content $VolumeIndex -Raw -Encoding UTF8 | ConvertFrom-Json
        $h = @{}
        foreach ($p in $o.PSObject.Properties) { $h[$p.Name] = $p.Value }
        return $h
    } catch { return @{} }
}

function Update-VolumeIndex([string]$key, [hashtable]$fields) {
    $idx = Read-VolumeIndex
    $cur = @{}
    if ($idx.ContainsKey($key)) { foreach ($p in $idx[$key].PSObject.Properties) { $cur[$p.Name] = $p.Value } }
    foreach ($k in $fields.Keys) { $cur[$k] = $fields[$k] }
    $idx[$key] = [pscustomobject]$cur
    ([pscustomobject]$idx | ConvertTo-Json -Depth 5) | Set-Content -Path $VolumeIndex -Encoding UTF8
}

function Resolve-VolumeKey([string]$L) {
    if (Test-Path -LiteralPath "${L}:\") {
        $i = Get-DriveInfo $L
        return (ConvertTo-VolumeKey $i.Serial $L)
    }
    $idx = Read-VolumeIndex
    $hit = $idx.Keys | Where-Object { $idx[$_].DriveLetter -eq $L.ToUpper() } |
           Sort-Object { [string]$idx[$_].LastBackupUtc } -Descending | Select-Object -First 1
    return $hit
}

#--------------------------------------------------------------------
# 저장소 초기화
#--------------------------------------------------------------------
function Invoke-Init {
    if (Test-Path (Join-Path $ResticRepo 'config')) {
        Write-Log "이미 초기화된 저장소입니다: $ResticRepo" 'WARN'
        return
    }
    if (-not (Test-Path $PasswordFile)) {
        $bytes = New-Object byte[] 32
        [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        $pw = [Convert]::ToBase64String($bytes)
        New-Item -ItemType Directory -Force -Path (Split-Path $PasswordFile) | Out-Null
        # BOM 없이 써야 restic 이 비밀번호를 정확히 읽는다
        [System.IO.File]::WriteAllText($PasswordFile, $pw, (New-Object System.Text.UTF8Encoding($false)))

        # 본인과 SYSTEM 만 읽을 수 있도록 ACL 제한
        try {
            $acl = Get-Acl $PasswordFile
            $acl.SetAccessRuleProtection($true, $false)
            $acl.Access | ForEach-Object { $acl.RemoveAccessRule($_) | Out-Null }
            foreach ($who in @("$env:USERDOMAIN\$env:USERNAME", 'NT AUTHORITY\SYSTEM')) {
                $acl.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule(
                    $who, 'FullControl', 'Allow')))
            }
            Set-Acl -Path $PasswordFile -AclObject $acl
        } catch { Write-Log "비밀번호 파일 ACL 설정 실패: $($_.Exception.Message)" 'WARN' }

        Write-Host ""
        Write-Host "==================================================================" -ForegroundColor Yellow
        Write-Host " Restic 저장소 비밀번호가 생성되었습니다. 지금 한 번만 표시됩니다." -ForegroundColor Yellow
        Write-Host ""
        Write-Host "   $pw" -ForegroundColor Cyan
        Write-Host ""
        Write-Host " 이 비밀번호를 잃으면 백업 전체가 영구 복구 불가입니다." -ForegroundColor Red
        Write-Host " C: 디스크가 죽으면 $PasswordFile 도 같이 사라집니다." -ForegroundColor Red
        Write-Host " 반드시 다른 매체(비밀번호 관리자, 종이, 다른 USB)에 지금 옮기세요." -ForegroundColor Yellow
        Write-Host "==================================================================" -ForegroundColor Yellow
        Write-Host ""
    }
    Initialize-ResticEnv | Out-Null
    New-Item -ItemType Directory -Force -Path $ResticRepo | Out-Null
    $r = Invoke-Restic @('init')
    if ($r.Code -ne 0) { Write-Log "저장소 초기화 실패 (exit $($r.Code))" 'ERROR'; exit 1 }
    Write-Log "Restic 저장소 초기화 완료: $ResticRepo"
}

#--------------------------------------------------------------------
# 제외 패턴 파일 생성 (드라이브별)
#--------------------------------------------------------------------
function New-ExcludeFile([string]$L) {
    $lines = New-Object System.Collections.Generic.List[string]
    foreach ($n in $ExcludeDirNames)  { $lines.Add($n) }      # 모든 깊이에서 이름 일치
    foreach ($n in $ExcludeFileNames) { $lines.Add($n) }
    # OS 디렉터리는 드라이브 최상위에서만 제외 (하위의 동명 폴더는 보존)
    foreach ($d in $SystemTopDirs)    { $lines.Add("${L}:\$d") }

    $f = Join-Path $MetaRoot ("exclude_{0}.txt" -f $L)
    [System.IO.File]::WriteAllLines($f, $lines, (New-Object System.Text.UTF8Encoding($false)))
    return $f
}

#--------------------------------------------------------------------
# 백업
#--------------------------------------------------------------------
function Get-LatestSnapshotId([string]$key) {
    $r = Invoke-Restic @('snapshots','--tag',"vol=$key",'--latest','1','--json') -Quiet
    if ($r.Code -ne 0) { return $null }
    try {
        $j = ($r.Output -join "`n") | ConvertFrom-Json
        if ($j -and $j.Count) { return $j[0].short_id }
        if ($j -and $j.short_id) { return $j.short_id }
    } catch { }
    return $null
}

function Invoke-DriveBackup([string]$L) {
    if ($L -notmatch '^[A-Za-z]$') { Write-Log "잘못된 드라이브 문자('$L') - 건너뜁니다." 'ERROR'; return }
    $L = $L.ToUpper()
    if (-not (Test-Path -LiteralPath "${L}:\")) { Write-Log "${L}: 에 접근할 수 없습니다 - 건너뜁니다." 'ERROR'; return }

    $info = Get-DriveInfo $L
    $key  = ConvertTo-VolumeKey $info.Serial $L
    if ($key -like 'LTR-*') {
        Write-Log "$L : 볼륨 시리얼을 읽을 수 없어 문자 기반 키('$key')를 사용합니다. 다른 장치와 섞일 수 있습니다." 'WARN'
    }

    # 여유 공간 확인. 중복 제거 때문에 필요량 예측이 불가능하므로 "남은 공간" 기준으로만 막는다.
    if (-not $NoSpaceCheck) {
        $dst = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='${RootDriveLetter}:'" -ErrorAction SilentlyContinue
        if ($dst) {
            $freeGB = [math]::Round($dst.FreeSpace/1GB,1)
            if ($freeGB -lt $FreeMarginGB) {
                Write-Log ("{0} : {1}: 여유 공간 {2}GB < 최소 {3}GB - 백업을 건너뜁니다. (-NoSpaceCheck 로 무시 가능)" -f $L, $RootDriveLetter, $freeGB, $FreeMarginGB) 'ERROR'
                return
            }
        }
    }

    $excl   = New-ExcludeFile $L
    $parent = Get-LatestSnapshotId $key

    $rArgs = @('backup', "${L}:\",
              '--tag', "vol=$key",
              '--tag', "label=$($info.Label)",
              '--tag', "letter=$L",
              '--exclude-file', $excl,
              '--exclude-caches',
              '--host', $env:COMPUTERNAME,
              '--no-scan')
    # 드라이브 문자가 바뀌면 restic 이 부모 스냅샷을 못 찾아 전체를 다시 훑는다.
    # 같은 볼륨키의 최신 스냅샷을 부모로 명시해 그 문제를 막는다.
    if ($parent) { $rArgs += @('--parent', $parent) }
    if ($UseVss) { $rArgs += '--use-fs-snapshot' }

    Write-Log "$L : 백업 시작 ($key / 라벨: $($info.Label) / 부모: $(if($parent){$parent}else{'없음-최초'}))"
    $r = Invoke-Restic $rArgs

    # restic 종료코드: 0 성공, 1 실패, 3 일부 파일 읽기 실패(나머지는 백업됨)
    switch ($r.Code) {
        0 { Write-Log "$L : 백업 완료" }
        3 { Write-Log "$L : 백업 완료 (일부 파일을 읽지 못함 - 사용 중이거나 권한 없음. -UseVss 고려)" 'WARN' }
        default {
            Write-Log "$L : 백업 실패 (exit $($r.Code)). 장치를 다시 꽂으면 이어서 진행됩니다." 'ERROR'
            Update-VolumeIndex $key @{ DriveLetter=$L; Label=$info.Label; LastResult="fail($($r.Code))"
                                       LastAttemptUtc=(Get-Date).ToUniversalTime().ToString('o') }
            return
        }
    }

    Update-VolumeIndex $key @{
        DriveLetter    = $L
        Label          = $info.Label
        Serial         = $info.Serial
        SizeGB         = $info.SizeGB
        LastResult     = "ok($($r.Code))"
        LastBackupUtc  = (Get-Date).ToUniversalTime().ToString('o')
        LastAttemptUtc = (Get-Date).ToUniversalTime().ToString('o')
    }
}

#--------------------------------------------------------------------
# 검증: 저장소 무결성 + 아직 반영 안 된 데이터량
#--------------------------------------------------------------------
function Invoke-Verify([string]$L, [string]$Key) {
    if (-not $Key) {
        if ($L -match '^[A-Za-z]$') { $Key = Resolve-VolumeKey $L.ToUpper() }
        if (-not $Key) { Write-Log "대상 볼륨을 찾을 수 없습니다." 'ERROR'; return }
    }
    $idx = Read-VolumeIndex
    $meta = if ($idx.ContainsKey($Key)) { $idx[$Key] } else { $null }
    if (-not $L -and $meta) { $L = [string]$meta.DriveLetter }

    Write-Host "`n===== 검증: $Key (라벨: $($meta.Label) / 최근 문자: ${L}:) ====="

    # (1) 저장소 무결성
    Write-Host "  [1/3] 저장소 무결성 검사..."
    $chkArgs = @('check')
    if ($CheckData) { $chkArgs += '--read-data-subset=5%' }
    $c = Invoke-Restic $chkArgs -Quiet
    if ($c.Code -eq 0) { Write-Host "    [OK] 저장소 손상 없음$(if($CheckData){' (데이터 5% 재읽기 포함)'})" }
    else { Write-Host "    [경고] 저장소 검사 실패 (exit $($c.Code))" -ForegroundColor Red
           $c.Output | Select-Object -Last 10 | ForEach-Object { Write-Host "      $_" } }

    # (2) 스냅샷 목록
    Write-Host "  [2/3] 이 볼륨의 스냅샷:"
    Invoke-Restic @('snapshots','--tag',"vol=$Key",'--compact') | Select-Object -ExpandProperty Output |
        ForEach-Object { Write-Host "    $_" }

    # (3) 드라이브가 연결되어 있으면 dry-run 으로 미반영 데이터량 계산
    Write-Host "  [3/3] 아직 백업에 반영되지 않은 데이터:"
    if (-not $L -or -not (Test-Path -LiteralPath "${L}:\")) {
        Write-Host "    드라이브가 연결되어 있지 않아 대조를 건너뜁니다."
        if ($meta) { Write-Host "    마지막 백업: $($meta.LastBackupUtc) / 결과: $($meta.LastResult)" }
        return
    }
    $excl = New-ExcludeFile $L
    $p    = Get-LatestSnapshotId $Key
    $a = @('backup', "${L}:\", '--dry-run', '--json', '--tag', "vol=$Key",
           '--exclude-file', $excl, '--exclude-caches', '--host', $env:COMPUTERNAME)
    if ($p) { $a += @('--parent', $p) }
    $d = Invoke-Restic $a -Quiet
    $summary = $null
    foreach ($line in $d.Output) {
        try { $o = "$line" | ConvertFrom-Json } catch { continue }
        if ($o.message_type -eq 'summary') { $summary = $o }
    }
    if ($summary) {
        Write-Host ("    신규 {0}개 / 변경 {1}개 / 미변경 {2}개" -f $summary.files_new, $summary.files_changed, $summary.files_unmodified)
        Write-Host ("    추가로 저장될 용량: 약 {0:N1} MB" -f ($summary.data_added/1MB))
        if ($summary.files_new -eq 0 -and $summary.files_changed -eq 0) {
            Write-Host "    [OK] 드라이브와 최신 스냅샷이 일치합니다." -ForegroundColor Green
        }
    } else {
        Write-Host "    dry-run 결과를 해석하지 못했습니다 (exit $($d.Code))."
    }
}

#--------------------------------------------------------------------
# 유지보수: 보존 정책 + 무결성
#--------------------------------------------------------------------
function Invoke-Maintain([switch]$Force) {
    if (-not $Force -and (Test-Path $StampFile)) {
        try {
            $last = [datetime]::Parse((Get-Content $StampFile -Raw))
            if ((Get-Date) - $last -lt (New-TimeSpan -Days $MaintainEveryDays)) { return }
        } catch { }
    }
    Write-Log "유지보수 시작 (보존: last=$KeepLast daily=$KeepDaily weekly=$KeepWeekly monthly=$KeepMonthly)"
    $r = Invoke-Restic @('forget','--group-by','tags',
                         '--keep-last',   "$KeepLast",
                         '--keep-daily',  "$KeepDaily",
                         '--keep-weekly', "$KeepWeekly",
                         '--keep-monthly',"$KeepMonthly",
                         '--prune')
    if ($r.Code -ne 0) { Write-Log "forget/prune 실패 (exit $($r.Code))" 'ERROR' }

    $chkArgs = @('check'); if ($CheckData) { $chkArgs += '--read-data-subset=5%' }
    $c = Invoke-Restic $chkArgs -Quiet
    if ($c.Code -eq 0) { Write-Log "저장소 무결성 정상" } else { Write-Log "저장소 무결성 검사 실패 (exit $($c.Code))" 'ERROR' }

    (Get-Date).ToString('o') | Set-Content -Path $StampFile -Encoding UTF8
    Write-Log "유지보수 완료"
}

#--------------------------------------------------------------------
# 상태 / 스냅샷 / 복구
#--------------------------------------------------------------------
function Show-Status {
    Write-Host "`n===== 볼륨별 백업 상태 ====="
    $idx = Read-VolumeIndex
    if (-not $idx.Count) { Write-Host "  기록된 백업이 없습니다."; return }
    $idx.Keys | Sort-Object | ForEach-Object {
        $v = $idx[$_]
        [pscustomobject]@{
            Volume    = $_
            Label     = $v.Label
            Drive     = if ($v.DriveLetter) { "$($v.DriveLetter):" } else { '-' }
            SizeGB    = $v.SizeGB
            LastBackup= $v.LastBackupUtc
            Result    = $v.LastResult
        }
    } | Format-Table -AutoSize

    Write-Host "  저장소 사용량:"
    Invoke-Restic @('stats','--mode','raw-data') -Quiet | Select-Object -ExpandProperty Output |
        ForEach-Object { Write-Host "    $_" }
}

function Show-Snapshots([string]$Key) {
    $a = @('snapshots')
    if ($Key) { $a += @('--tag', "vol=$Key") }
    Invoke-Restic $a | Out-Null
}

function Invoke-RestoreSnapshot([string]$Id, [string]$Target) {
    if (-not $Id)     { Write-Host "-SnapshotId 를 지정하세요. 목록: -Mode Snapshots"; exit 1 }
    if (-not $Target) { Write-Host "-RestoreTarget 을 지정하세요 (예: -RestoreTarget D:\복구)"; exit 1 }
    New-Item -ItemType Directory -Force -Path $Target | Out-Null
    Write-Log "복구 시작: $Id -> $Target"
    $r = Invoke-Restic @('restore', $Id, '--target', $Target)
    if ($r.Code -eq 0) { Write-Log "복구 완료: $Target" } else { Write-Log "복구 실패 (exit $($r.Code))" 'ERROR' }
}

#--------------------------------------------------------------------
# 진입점
#--------------------------------------------------------------------
if ($Mode -ne 'Scan') {
    if (-not (Initialize-ResticEnv)) {
        Write-Log "비밀번호 파일이 없습니다: $PasswordFile" 'ERROR'
        Write-Host "  먼저 -Mode Init 을 실행하세요."
        exit 1
    }
    if ($Mode -ne 'Init' -and -not (Test-Path (Join-Path $ResticRepo 'config'))) {
        Write-Log "Restic 저장소가 없습니다: $ResticRepo" 'ERROR'
        Write-Host "  먼저 -Mode Init 을 실행하세요."
        exit 1
    }
}

switch ($Mode) {
    'Scan'  { Show-Scan }
    'Init'  { Invoke-Init }

    'BackupNow' {
        # 비정상 종료로 남은 잠금 해제 (다중 인스턴스는 스케줄러의 IgnoreNew 가 막는다)
        Invoke-Restic @('unlock') -Quiet | Out-Null

        if ($Letter) {
            $L = $Letter.TrimEnd(':').ToUpper()
            if (-not (Test-Path "${L}:\")) { Write-Log "${L}: 드라이브가 없습니다." 'ERROR'; exit 1 }
            $hit = @(Test-SystemVolume $L)
            if ($hit.Count -and -not $IncludeSystemVolumes) {
                Write-Log ("{0}: 시스템 볼륨으로 감지되어 건너뜁니다 ({1}). 강제하려면 -IncludeSystemVolumes" -f $L, ($hit -join ' / ')) 'ERROR'
                exit 1
            }
            if ($L -eq $RootDriveLetter) { Write-Log "${L}: 백업 저장 드라이브 자신은 백업할 수 없습니다." 'ERROR'; exit 1 }
            Invoke-DriveBackup $L
        }
        else {
            $targets = @(Get-TargetDrives)
            if (-not $targets.Count) {
                Write-Log "백업 대상 드라이브가 없습니다. 'Scan' 모드로 제외 사유를 확인하세요." 'WARN'
                exit 0
            }
            Write-Log ("자동 감지된 백업 대상: {0}" -f (($targets | ForEach-Object { "${_}:" }) -join ', '))
            foreach ($t in $targets) { Invoke-DriveBackup $t }
        }
        # 주기가 지났을 때만 유지보수 수행 (5분마다 prune 을 돌리면 안 된다)
        Invoke-Maintain
    }

    'Snapshots' {
        $k = if ($VolumeId) { $VolumeId } elseif ($Letter) { Resolve-VolumeKey ($Letter.TrimEnd(':').ToUpper()) } else { $null }
        Show-Snapshots $k
    }

    'Verify' {
        if ($VolumeId)   { Invoke-Verify -L '' -Key $VolumeId }
        elseif ($Letter) { Invoke-Verify -L ($Letter.TrimEnd(':').ToUpper()) -Key $null }
        else {
            $targets = @(Get-TargetDrives)
            if (-not $targets.Count) { Write-Host "검증할 대상 드라이브가 없습니다."; exit 1 }
            foreach ($t in $targets) { Invoke-Verify -L $t -Key $null }
        }
    }

    'Restore'  { Invoke-RestoreSnapshot $SnapshotId $RestoreTarget }
    'Maintain' { Invoke-Restic @('unlock') -Quiet | Out-Null; Invoke-Maintain -Force }
    'Status'   { Show-Status }
}
