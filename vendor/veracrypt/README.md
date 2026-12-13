# VeraCrypt 설치 MSI (저장소 내장, 조각 분할)

C: 가 모자라 녹화를 다른 드라이브로 넘길 때 암호 컨테이너로 쓰는 VeraCrypt
(src/syncnote/vault.py)를, **외부 다운로드·winget 없이** 설치하려고 공식 MSI 를 조각으로
나눠 저장소에 넣어 둡니다. 클론만 하면 설치에 필요한 것이 다 들어 있습니다.

- 파일: `VeraCrypt_Setup_x64_1.26.31.msi.001` .. `.004` (16MB 단위 raw 바이너리)
- 원본: VeraCrypt 1.26.31 Windows x64 MSI (공식 GitHub 릴리스, 자유 재배포 가능)
- 합친 뒤 SHA-256: `6b0dbcc1d6910ec9f045689dd29172b4ae825b5fdcdae1a2d5f1e5b692782265`
- 서명: Authenticode `CN=IDRIX SARL` (설치 전 서명·해시를 다시 확인함)

## 쓰임
`python -m syncnote.vault --install` 또는 `scripts/install_vault.bat`(관리자) 이 조각을 합쳐
`%TEMP%` 에 MSI 를 복원 → SHA-256·서명 확인 → 실제 설치 마법사 창을 띄워
`scripts/vault_wizard_install.ps1` 이 UI Automation 으로 버튼을 눌러 설치합니다(`/qn` 무음 설치 안 씀). 조각은
그대로 두고(저장소에 유지), 복원한 임시 MSI 만 지웁니다.

## 버전 올릴 때(조각 다시 만들기)
```
# 새 MSI 를 받은 뒤(PowerShell)
$msi = "VeraCrypt_Setup_x64_<버전>.msi"
$b = [IO.File]::ReadAllBytes($msi); $c = 16MB
for ($i=0; $i -lt [math]::Ceiling($b.Length/$c); $i++) {
  $s=$i*$c; $n=[math]::Min($c,$b.Length-$s); $p=New-Object byte[] $n
  [Array]::Copy($b,$s,$p,0,$n); [IO.File]::WriteAllBytes("$msi.$(($i+1).ToString('000'))",$p) }
```
그리고 src/syncnote/vault.py 의 MSI_VERSION·MSI_SHA256 을 새 값으로 바꾸세요.
