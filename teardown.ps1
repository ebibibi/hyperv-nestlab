#Requires -Version 5.1
<#
.SYNOPSIS
  構築した検証環境を一発で削除する (bootstrap.ps1 の対になるエントリ)。

.DESCRIPTION
  既定で「L1 VM」と「中の L2 すべて」、および「制御 VM」を削除する。
  L2 は L1 のラボストア(VHDX)内に入れ子で存在するため、L1 VM とその全 attach
  ディスク (OS + labstore) を消せば L2 もまとめて消える (個別操作は不要)。

  既定で残すもの (再構築を速くするため):
    - CtrlNAT 仮想スイッチ / NetNat      … -IncludeSwitch で削除 (他のラボと共有中の NAT は残す)
    - build/ の成果物 (SSH 鍵 / resolved.json / host-cred.json) … -IncludeBuild で削除

  破壊的操作なので、-Force を付けない限り 'yes' の入力を求める。

.PARAMETER LabId            bootstrap.ps1 -LabId で作ったラボだけを対象にする (build/<LabId>)。
.PARAMETER KeepControlNode  制御 VM (nested-lab-ctrl) を残す。
.PARAMETER IncludeSwitch    CtrlNAT スイッチと NetNat も削除する (完全クリーン)。
.PARAMETER IncludeBuild     build/ の成果物 (鍵・resolved.json 等) も削除する。
.PARAMETER Force            確認プロンプトを出さずに削除する。

.EXAMPLE
  .\teardown.ps1                       # 確認の上 L1(+L2) と制御 VM を削除
.EXAMPLE
  .\teardown.ps1 -LabId lab2 -IncludeSwitch -IncludeBuild   # lab2 だけを完全削除
.EXAMPLE
  .\teardown.ps1 -KeepControlNode -Force
.EXAMPLE
  .\teardown.ps1 -IncludeSwitch -IncludeBuild -Force   # スイッチ/成果物まで完全削除
#>
[CmdletBinding()]
param(
    [string]$ModelPath,
    [string]$LabId,
    [string]$ControlNodeName,
    # L0 switch of the control network (control-node/Ensure-ControlNode.ps1). Not l1.nat.switch,
    # which is the NAT switch inside the L1 and does not exist on L0.
    [string]$SwitchName,
    [switch]$KeepControlNode,
    [switch]$IncludeSwitch,
    [switch]$IncludeBuild,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot
. (Join-Path $RepoRoot "scripts\HyperVLab.psm1.ps1")
function Log($m){ Write-Host "  [teardown] $m" -ForegroundColor DarkCyan }

$buildDir = Get-LabBuildDir -RepoRoot $RepoRoot -LabId $LabId
if (-not $ModelPath) { $ModelPath = Join-Path $buildDir "resolved.json" }
$lab = Get-LabContext -ModelPath $ModelPath -LabId $LabId
# 別のラボのモデルを渡されたまま進むと、名前と build の対象が食い違う
if ([string]$lab.id -ne [string]$LabId) { throw "$ModelPath は lab_id '$($lab.id)' のモデルです。-LabId を合わせてください。" }
if (-not $ControlNodeName) { $ControlNodeName = $lab.control_node }
if (-not $SwitchName) { $SwitchName = $lab.ctrl_switch }

# resolved.json から L1 名 / スイッチ名 / L2 名を取得 (無ければ既定にフォールバック)
$l1Name = $null; $l2Names = @()
if (Test-Path $ModelPath) {
    $m = Get-Content $ModelPath -Raw | ConvertFrom-Json
    $l1Name = $m.l1.name
    $l2Names = @($m.vms | ForEach-Object { $_.name })
} else {
    Log "resolved.json が見つかりません ($ModelPath)。L1 名は -ModelPath で渡すか、build を残してください。"
}

# 削除対象の VM を確定 (存在するものだけ)
$vmTargets = @()
if ($l1Name) { $vmTargets += $l1Name }
if (-not $KeepControlNode) { $vmTargets += $ControlNodeName }
$vmTargets = @($vmTargets | Where-Object { Get-VM -Name $_ -ErrorAction SilentlyContinue })

# --- 削除対象の提示 ---
Write-Host ""
Write-Host "=============== 削除対象 ===============" -ForegroundColor Magenta
if ($l1Name) {
    $l2disp = if ($l2Names) { $l2Names -join ', ' } else { 'なし' }
    Write-Host ("  L1 VM        : {0}  (ディスクごと削除 → 中の L2 も消滅: {1})" -f $l1Name, $l2disp)
} else {
    Write-Host "  L1 VM        : (モデル不明 — resolved.json なし)" -ForegroundColor Yellow
}
if (-not $KeepControlNode) { Write-Host ("  制御 VM      : {0}" -f $ControlNodeName) }
if ($IncludeSwitch)        { Write-Host ("  NAT スイッチ : {0} (+ 他のラボが使っていない NAT)" -f $SwitchName) }
if ($IncludeBuild)         { Write-Host ("  成果物       : {0} (鍵 / resolved.json / host-cred.json)" -f $buildDir) }
if (-not $vmTargets -and -not $IncludeSwitch -and -not $IncludeBuild) {
    Write-Host "  (削除対象が見つかりませんでした。既に削除済みかもしれません)" -ForegroundColor Yellow
}
if (-not $IncludeSwitch) { Write-Host "  ※ $SwitchName スイッチは残します (-IncludeSwitch で削除)" -ForegroundColor DarkGray }
if (-not $IncludeBuild)  { Write-Host "  ※ build/ の成果物は残します (-IncludeBuild で削除)" -ForegroundColor DarkGray }
Write-Host "========================================" -ForegroundColor Magenta

if (-not $vmTargets -and -not $IncludeSwitch -and -not $IncludeBuild) { exit 0 }

# --- 確認 ---
if (-not $Force) {
    $ans = Read-Host "本当に削除しますか? 続行するには 'yes' と入力"
    if ($ans -ne 'yes') { Log "中止しました (何も削除していません)"; exit 0 }
}

# --- VM 削除 (VM + 全 attach ディスク + 残骸フォルダ) ---
$dataRoot = if (Get-Command Get-LabDataRoot -ErrorAction SilentlyContinue) { Get-LabDataRoot -RepoRoot $RepoRoot } else { Join-Path $RepoRoot "data" }
foreach ($name in $vmTargets) {
    Log "削除中: $name (停止 → VM 削除 → ディスク削除)"
    [void](Remove-LabVm -Name $name)
    $vmDir = Join-Path (Join-Path $dataRoot "vms") $name
    if (Test-Path $vmDir) { Remove-Item $vmDir -Recurse -Force -ErrorAction SilentlyContinue }
    Log "削除完了: $name"
}

# --- NAT スイッチ (任意) ---
if ($IncludeSwitch) {
    [void](Remove-NatNetwork -SwitchName $SwitchName)
    Log "NAT スイッチ削除: $SwitchName"
}

# --- build 成果物 (任意) ---
if ($IncludeBuild) {
    if ($LabId) {
        # 資格情報ファイルと一緒に、このラボ専用の管理者ユーザーと WinRM の許可も片付ける
        & (Join-Path $RepoRoot "scripts\Ensure-LabServiceUser.ps1") -RepoRoot $RepoRoot -ModelPath $ModelPath -User $lab.service_user -Remove
        Remove-NetFirewallRule -Name "NestedLab-WinRM-HTTP-In-$LabId" -ErrorAction SilentlyContinue
    }
    Remove-LabBuild -BuildDir $buildDir
    Log "成果物を削除: $buildDir"
}

Write-Host ""
Log "環境削除 完了。再構築は bootstrap.ps1 を実行してください。"
exit 0
