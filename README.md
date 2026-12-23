# hyperv-nestlab

**宣言的・冪等な Nested Hyper-V ラボ構築基盤。**
既存の Hyper-V サーバー 1 台さえあれば、`bootstrap.ps1` ひとつで制御 VM (Ansible 内蔵) を
自己構築し、YAML 宣言から Nested ホスト (L1) とその中の VM 群 (L2: Windows / Linux /
Active Directory ドメイン / クラスタ) を、どこでも同じ形で再現します。

> 設計の全体像は [`plan.md`](plan.md)、宣言設定の文法は [`schema.md`](schema.md)、
> 作業メモ・ハマりどころは [`CLAUDE.md`](CLAUDE.md) を参照。

---

## 3 つの絶対基準

1. **前提は「Hyper-V サーバーがあること」だけ。** 制御環境・ツールはすべて自己ブートストラップ
   (制御 VM、Ansible、qemu-img、cloud-init シード、golden イメージは DISM 標準ツールで生成。
   Packer/ADK/oscdimg などの外部依存を持たない)。
2. **どの環境でも決定論的に同じ環境になる。** 版固定 (`assets/images.yml`) + SHA256 検証 +
   ベンダリング + 単一の宣言ファイル。再実行は冪等収束 (2 回流して no-change が受け入れ条件)。
3. **誰でも使い回せる。** 単一エントリ `bootstrap.ps1`、ハードコードされたパス/名前なし、
   データはリポジトリ配下に自己完結 (`data/`)、本ドキュメント同梱。

---

## アーキテクチャ (3 層)

```
L0  物理 Hyper-V ホスト  ── あなたが用意する唯一の前提
│
├─ 制御 VM (Ubuntu + Ansible)            CtrlNAT 10.20.0.10   ← bootstrap が自己構築
│
└─ L1: Nested Hyper-V ホスト VM           CtrlNAT 10.20.0.20
     │   (静的メモリ / ExposeVirtualizationExtensions / MACスプーフィング)
     │   ラボストア L:  ← golden / L2 VM / cloud-init シードを集約 (大容量・差分の置き場)
     │
     └─ LabNAT 10.10.0.0/24  (L1内NAT自己完結 — L2 は L1 の中で閉じる)
          ├─ L2: Windows Server 2025   (golden の差分ディスクから一瞬で作成)
          ├─ L2: Ubuntu 24.04          (cloud image の差分 + cloud-init NoCloud シード)
          ├─ L2: dc01 (AD フォレスト)   ← 新規フォレストに昇格
          └─ L2: mem01 …               ← ドメイン参加
```

### 役割分担 — PowerShell / PowerShell Direct と Ansible のハイブリッド

「Ansible 一本」ではなく、**3 つの道具を使い分ける**。分担の境界は **「対象に IP + WinRM がもう在るか」**:
それが整うまで（と L0 操作）は PowerShell、整った後の“内側の定常構成”だけ Ansible が宣言的に仕上げる。

| 層・操作 | 実行主体 | 接続方式 |
|---|---|---|
| **L0 操作** (NAT / L1作成 / 制御VM / golden配送 / ラボストア / 削除) | ホスト **PowerShell** (Hyper-V cmdlet) | ローカル |
| **“ネットワーク前”ブートストラップ** (L1/L2 の 静的IP・WinRM有効化・改名・日本語キーボード・RDP / AD 昇格・参加) | ホスト **PowerShell Direct** | (二段) PowerShell Direct (VMBus, L0→L1→L2) |
| **IP+WinRM 後の L1/L2 内部** (Hyper-V役割+LabNAT=`setup_l1` / L2作成=`create_l2` / クラスタ+S2D=`create_cluster`) | **Ansible** | 制御VM → WinRM → L1/L2 |

> **なぜ混在するか**: Ansible は IP+WinRM が前提なので、それが無い“作りたて/壊れた”段階や L0 の操作には
> 使えない。そこを **PowerShell Direct (VMBus)** が埋める（物理ネットワーク非依存で、再起動をまたぐ再接続も
> 確実 — 原則①）。AD 昇格は DC への二段ホップを伴うため PowerShell Direct。L2 は LabNAT 内に隔離され
> 制御VMから直接届かないため、いずれも L1 を踏み台にする (Windows=二段 PS Direct / Linux=L1 から SSH)。

> **構築後、どの VM にどう入るか**（SSH / WinRM / Hyper-V マネージャー / PowerShell Direct の
> 使い分け、接続マトリクス、トポロジ図）は [`docs/access-guide.md`](docs/access-guide.md) を参照。
> `bootstrap.ps1` 完了時にも実環境の値で接続サマリ (`Write-ConnectionInfo`) が表示される。

---

## クイックスタート

### 前提
- **実行は PowerShell 7 (`pwsh`) を推奨。** 本リポジトリの `.ps1` は UTF-8 (BOM なし) + 日本語コメント/文字列を
  含む。Windows PowerShell 5.1 は BOM なしスクリプトを ANSI コードページ (日本語環境=cp932) として読むため、
  日本語が化けて**構文エラーで落ちる**ことがある (例: `teardown.ps1`)。pwsh 7 は `.ps1` を既定で UTF-8 として
  読むので、そのまま正しく動く。ホストに pwsh が無ければ `winget install Microsoft.PowerShell` 等で導入する。
  （※ 全 `.ps1` を **UTF-8 with BOM** で保存し直せば 5.1 でも動くが、本プロジェクトは **pwsh 7 前提で統一**する。
  詳細は [`KB/0017`](KB/0017-run-ps1-with-pwsh7.md)。）
- Windows Server / Windows 11 等で **Hyper-V 役割が有効**であること (これだけ)。
- Python (pyyaml + jsonschema) … 設定の検証/解決に使用。
- イメージ(Windows Server 2025 評価版 ISO / Ubuntu cloud image)は **すべて自動ダウンロード**。
  Windows ISO はフォーム登録なしの固定直リンクから取得するため、利用者の手作業は不要。
  別言語/別版にしたい場合のみ `assets/images.yml` の `iso_url` を差し替える。

### 実行
> **PowerShell 7 (`pwsh`) で実行すること** (上記「前提」参照)。下記は pwsh セッション内、または
> `pwsh -File .\bootstrap.ps1 ...` の形で。SSH 越しに叩く場合も `pwsh -NoProfile -File ...` を使う。

```powershell
# まず DryRun で構築プランと必要イメージだけ確認 (VM は作らない)
.\bootstrap.ps1 -L1 l1\standard-host.yml -L2 l2\minimal-windows.yml -DryRun

# 本番実行 (制御VM自己構築 → L1 → L2 → (あれば)AD まで一括・冪等)
.\bootstrap.ps1 -L1 l1\standard-host.yml -L2 l2\ad-forest.yml
```

既存フォレストを**単一フォレスト・複数ドメイン・各ドメイン複数 DC**へ拡張する手順は
[`docs/multi-domain-ad-lab.md`](docs/multi-domain-ad-lab.md) を参照してください。

`bootstrap.ps1` の流れ:
1. プリフライト (Hyper-V / Python / 設定ファイル)
2. 検証 + 解決 (`tools/resolve.py` → `build/resolved.json`)
3. イメージ整備 (Ubuntu 自動取得 / Windows golden を DISM で生成)
4. L0→L1 プロビジョニング → ホスト WinRM → 制御 VM 構築 → ラボストア増設 → golden 配送
5. L1 内 Hyper-V+LabNAT (Ansible) → L2 作成 (Ansible) → AD 構築 (PowerShell Direct)

再実行すれば全工程が冪等に収束します (no-change が受け入れ条件)。
完了時に**フェーズ別の構築時間**と合計を表示します。

### リソース変更 (展開済み VM の vCPU / メモリ)
宣言ファイルの `cpu` / `memory_gb`（L1 は `l1.cpu` / `l1.memory_gb`）を書き換えて `bootstrap.ps1` を再実行すれば、
**既存 VM もその値へ冪等に収束**します。静的メモリ・CPU 数の変更は Hyper-V 仕様で VM オフ必須のため、
**ドリフトのある VM だけ一旦停止→適用→再起動**されます（他は no-change）。詳細は [`KB/0018`](KB/0018-resize-existing-vm-resources.md)。
```powershell
# 例: l2/ad-forest.yml の memory_gb を 4 -> 8 に編集してから
.\bootstrap.ps1 -L1 l1\standard-host.yml -L2 l2\ad-forest.yml
```

### L2 を Azure Arc に登録する (arc)

L2 宣言に接続先 `azure_arc` を 1 か所書き、登録したい VM に `arc: true` を付けるだけで、
**Connected Machine agent の導入から `azcmagent connect` までを冪等に**行う。
インバウンド開放も VPN も踏み台も要らない（通信はアウトバウンド 443 のみ）。

```powershell
# 1) オンボード用サービスプリンシパルを作る (初回だけ。build/arc-cred.json が出力される)
.\scripts\New-ArcOnboarding.ps1 -SubscriptionId <sub> -ResourceGroup rg-nestlab-arc -Location japaneast

# 2) 宣言に沿って構築 -> Arc 登録まで一括
.\bootstrap.ps1 -L1 l1\standard-host.yml -L2 l2\arc-demo.yml
```

```yaml
# l2/arc-demo.yml (抜粋) — シークレットは書かない
azure_arc:
  resource_group: rg-nestlab-arc
  location: japaneast
defaults:
  arc: true
```

同梱の `l2/arc-demo.yml` は Windows Server 2025 と Ubuntu 24.04 を 1 台ずつ作り、両方を Arc に
登録する。登録後は Azure 側から **Run Command** でゲスト内のコマンドを実行できる
（実行には `Azure Connected Machine Resource Administrator` 以上が必要。オンボード用 SP は
最小権限のため含まない）。詳しい文法は [`schema.md`](schema.md) の「Azure Arc への登録」。

### L2 に Windows 機能を入れる (features / 例: IIS)
L2 VM の宣言に `features` を書くと、その Windows 機能を **Ansible (制御VM→WinRM, L1ルータ経由)** で冪等に導入します。
L2 のゲスト内構成は AD を除き **Ansible が本線**（クラスタ構築 `create_cluster.yml` と同じ経路）。
```yaml
# l2/*.yml の defaults / group / vm に書ける
groups:
  - name: members
    name_prefix: mem
    count: 1
    ip_from: 10.10.0.21
    features: [Web-Server, Web-Mgmt-Console, Web-Windows-Auth]   # ← IIS 一式
```
`bootstrap.ps1` 実行時、AD 参加の後に `configure_l2.yml`（role `l2_config` → `ansible.windows.win_feature`）が走る。

L0、L1、全Windows L2には、`configure_windows_baseline.yml` が最新stable PowerShellを
`winget install --id Microsoft.PowerShell --source winget` で冪等導入する。個別VMの
`features` / `applications` 宣言は不要で、今後追加するWindows VMも自動的に対象になる。

同じ場所へ `applications: [claude_code, microsoft_word]` を宣言すると、AD参加後に対象VMだけへClaude CodeとMicrosoft 365 Apps版Wordを冪等導入できる。Wordのライセンス認証とClaude Codeのアカウント認証は、対象ユーザーがRDPログオン後に行う。
`features` は冪等（既に入っていれば no-change）。`Web-Server` 以外の任意の Windows 機能名を並べられる。

ドメイン参加メンバーへの接続は **Kerberos**（FQDN + ドメイン管理者 UPN）で行う。制御 VM は
非ドメインの Linux なので、メンバーへ IP+NTLM では拒否される（`0x8009030e`）。`configure_l2.yml`
の前に `Ensure-ControlKerberos.ps1` が制御 VM に `krb5.conf`/`hosts`/`pywinrm[kerberos]` を用意し、
動的インベントリが該当 L2 を FQDN+Kerberos へ切り替える（クラスタノードは従来どおり / 詳細 `KB/0019`）。

### 環境の削除 (やり直し)
```powershell
# L1 + 中の L2 すべて + 制御 VM を削除 (確認あり)。L2 は L1 のディスクごと消える
.\teardown.ps1

# 確認なしで削除 / CtrlNAT スイッチや build 成果物まで消す完全クリーン
.\teardown.ps1 -Force
.\teardown.ps1 -IncludeSwitch -IncludeBuild -Force
```

### 1 台のホストに複数のラボを置く

`-LabId` (英小文字・数字・ハイフン、10 文字以内) を付けると、別のラボとして作れます。省略すれば従来どおりの単一ラボです。

```powershell
.\bootstrap.ps1 -L1 l1\standard-host.yml -L2 l2\minimal-windows.yml -LabId lab2
.\scripts\Get-LabStatus.ps1 -LabId lab2
.\teardown.ps1 -LabId lab2 -IncludeSwitch -IncludeBuild
```

| ラボごとに分かれるもの | `-LabId lab2` の例 |
|---|---|
| L0 上の VM | `lab2-nested-lab-01` / `lab2-nested-lab-ctrl` |
| L0 スイッチと制御サブネット | `lab2-CtrlNAT` / `10.20.1.0/24` (空いている番号を自動で割り当て、以後は固定) |
| 成果物 (鍵・確定モデル・資格情報) | `build/lab2/` |
| ホストのサービスユーザーと WinRM の許可 | `nestedlab-lab2` / `NestedLab-WinRM-HTTP-In-lab2` |

- L0 の NAT だけは全ラボで共有します (`NestLab-NAT`, `10.20.0.0/16`)。Windows の NAT は 1 ホストに 1 つしか持てないためです
  ([`KB/0035`](KB/0035-winnat-single-prefix-per-host.md))。`-LabId` 無しのラボが先にあると、その `CtrlNAT-NAT` を
  共有 NAT に置き換えるので、既存ラボの外向き通信が一瞬切れます。
- ラボ間の通信は遮断していません。分離が必要な検証では、ホストのファイアウォールで止めてください。
- Azure Arc を使うラボでは、`New-ArcOnboarding.ps1 -OutFile build\lab2\arc-cred.json` で資格情報を置きます。
- **実機では未確認です。** 名前・割り当て・NAT の共有は、Hyper-V のコマンドを模擬したテストでのみ確かめています。

削除後に `bootstrap.ps1` を実行すれば、まっさらから再構築できます。

完了すると、建った環境への接続先・資格情報・接続例が一覧表示されます
(`Write-ConnectionInfo`)。各 VM への入り方の詳細・図解は
[`docs/access-guide.md`](docs/access-guide.md) を参照。

---

## 宣言ファイル (L1 / L2 を分離)

L1 (ホスト土台) と L2 (中身) を別ファイルにし、L1 は使い回します。スキーマ詳細は
[`schema.md`](schema.md) を参照。パターン C (ハイブリッド: 既定 + count/ip_from の糖衣 +
overrides エスケープハッチ)。

### Kerberos (KDC プロキシ) の検証ラボ

「クライアント PC がドメインに参加していないと Kerberos は使えない」という説明が広く出回っているが、
実際には realm から KDC を解決できて KDC に到達できれば成立する。マシンアカウントは要らない。
`l2/kerberos-kdcproxy.yml` は、それを実験で確かめるための構成。

```powershell
.\bootstrap.ps1 -L1 l1\standard-host.yml -L2 l2\kerberos-kdcproxy.yml
```

- `dc01` に KDC プロキシ (KpsSvc) を立て、TCP 443 で Kerberos を DC へ中継する
- `cli01` はワークグループのまま。DNS は DC を向けず、realm は `ksetup /addkdc` で手動マッピングする
- `cli01` から DC への **88/tcp・88/udp は塞ぐ**。塞がないと直接 KDC に届いてしまい、
  「プロキシ経由で成立した」ことを証明できない
- `C:\lab\rdp` に対照付きの rdp ファイルが 2 つ出る。IP 指定 (NTLM に落ちる) と
  FQDN + `kdcproxyname` (Kerberos)。手順は同じディレクトリの `VERIFY.txt`

判定は `klist` に `krbtgt/CORP.CONTOSO.LOCAL` が出るかどうかと、接続先の
NTLM/Operational ログに NTLM の記録が残るかどうかで行う。

### サンプル
| ファイル | 内容 | 状態 |
|---|---|---|
| `l1/standard-host.yml` | 標準 Nested ホスト (8vCPU/32GB, LabNAT 10.10.0.0/24) | ✅ |
| `l2/minimal-windows.yml` | Windows Server 2025 を 1 台 | ✅ 実機検証 |
| `l2/minimal-linux.yml` | Ubuntu 24.04 を 1 台 (cloud-init) | ✅ 実機検証 |
| `l2/ad-forest.yml` | AD フォレスト dc01 + メンバ mem01 | ✅ 実機検証 |
| `l2/multi-lang.yml` | ゲスト言語選択のデモ (en / ja の Win + ja の Linux) | ✅ resolve/DryRun |
| `l2/fileserver-s2d.yml` | AD + 2ノード ファイルサーバクラスタ + S2D | 🚧 ロール足場 |
| `l2/kerberos-nonjoined.yml` | AD + ファイルサーバー + ワークグループ機 (非ドメイン参加から Kerberos が使えるかの検証) | 🚧 検証中 |
| `l2/kerberos-kdcproxy.yml` | 上記に KDC プロキシと妨害 (88遮断) を足した派生 | 🚧 未決着 |

最小の例 (`l2/minimal-windows.yml`):
```yaml
defaults: { cpu: 2, memory_gb: 4, os: windows_server_2025 }
groups:
  - { name: win, name_prefix: win, count: 1, ip_from: 10.10.0.51 }
```

### ゲスト(L2)の言語選択
L2 ごとに `language:` を指定するだけで、その言語の ISO を自動 DL し、その言語の golden を
作って起動する (`defaults` / `group` / `vm` / `overrides` で継承・上書き可)。
```yaml
groups:
  - { name: win-ja, count: 1, ip_from: 10.10.0.62, os: windows_server_2025, language: ja-jp }
  - { name: lin-ja, count: 1, ip_from: 10.10.0.63, os: ubuntu_2404,        language: ja-jp }
```
- **Windows**: `language` の ISO を取得し言語別 golden (`win2025-golden-<lang>.vhdx`) を生成。
- **Linux**: 単一 cloud image を使い cloud-init で `locale`(例 `ja_JP.UTF-8`)を設定。
- 利用可能言語は [`assets/images.yml`](assets/images.yml) の `windows_languages.catalog`
  (en-us / ja-jp / de-de / fr-fr / es-es / it-it / ko-kr / zh-cn / pt-br / ru-ru。LCID追加で拡張可)。
- **L1(ホスト/1段目)は安定性のため常に en-us 固定**(多言語化による不具合・複雑化を避けるため)。
  将来 GUI を付ける際は、この `language` 値をチェックボックス/ドロップダウンで選ぶ形にできる。

---

## 主要コンポーネント
| パス | 役割 |
|---|---|
| `bootstrap.ps1` | 単一エントリポイント |
| `tools/resolve.py` | L1+L2 宣言の検証 (JSON Schema + 意味検証) と確定モデルへの展開 |
| `schema/*.schema.json` | L1/L2 の JSON Schema |
| `scripts/Build-WindowsGoldenDism.ps1` | ISO から golden VHDX を DISM 生成 (oscdimg 不要) |
| `scripts/Get-UbuntuImage.ps1` | Ubuntu cloud image を版固定取得 → VHDX 変換 |
| `scripts/Invoke-HostProvision.ps1` | L0 上に L1 VM を冪等作成 |
| `scripts/Add-L1LabStore.ps1` | L1 に大容量ラボストア(L:)を増設・初期化 |
| `scripts/Copy-GoldenToL1.ps1` | golden/ベースを L1 へ Copy-VMFile 配送 |
| `scripts/Publish-L2Seeds.ps1` | Linux L2 の cloud-init シードを生成・配送 |
| `scripts/Initialize-AdForest.ps1` | L2 上に AD フォレスト構築 + ドメイン参加 |
| `scripts/Get-VmScreenshot.ps1` | L1 / L2（`-L1`）のコンソール画面を PNG で取得。ゲストに何も入れない。`-Wake` で消灯から復帰、`-Count` で連続撮影（[KB/0031](KB/0031-capture-guest-screen-from-host.md)） |
| `scripts/Send-VmKeys.ps1` | 仮想キーボードで Ctrl+Alt+Del・文字・キー（`Win+R` 等）を送る。サインイン画面や GUI の操作に |
| `scripts/Get-LabStatus.ps1` | 宣言モデルと稼働状態（制御VM / L1 / `-IncludeL2` で L2）を **JSON 1件**で出力。読み取り専用。モデル外の L2 も `managed: false` で表示。GUI・自動化から使う |
| `control-node/Ensure-ControlNode.ps1` | Ansible 内蔵 制御 VM を構築 |
| `control-node/Invoke-Ansible.ps1` | 制御 VM へ同期し playbook 実行 |
| `ansible/` | 動的インベントリ + ロール (nested_host / l1_network / l2_vm / ad / cluster_s2d / azure_local) |

---

## 開発・検証
```powershell
python -m pytest tests/ -q                 # resolver / スキーマのユニットテスト
python tools/resolve.py --l1 l1/standard-host.yml --l2 l2/ad-forest.yml --validate-only
```

---

## 設計上の要点・既知のハマりどころ
- **L2 OS ディスクは差分(ディファレンシング)ディスク**で golden/cloud image から作成。
  一瞬で済み容量も最小 (Windows L2 は初期 ~300MB)。
- **golden/L2 は L1 の OS ディスクではなくラボストア(L:)** に置く (L1 OS は宣言値へ拡張するが、用途を分離するため)。
- `ansible.windows.win_powershell` の引数は文字列で渡るため、数値は必ず `[int]` 等で型付け
  (`"4"*1GB` が文字列反復になり OutOfMemoryException になる)。
- 統合コンポーネント名はロケール依存のため ID で特定 (日本語ホスト対応)。
- group_vars は動的インベントリ隣接 (`ansible/inventory/group_vars/`) に置く。

---

## ステータス
- ✅ スキーマ / resolver / 検証 / DryRun プラン (pytest)
- ✅ L0→L1 冪等プロビジョニング (nested / 静的メモリ / MAC spoof)
- ✅ イメージ整備 (Windows=ISO直リンク自動DL→DISM golden / Ubuntu=固定URL自動DL+変換)
- ✅ 制御ノード自動構築 + 本線疎通 (制御VM Ansible → WinRM → Hyper-V)
- ✅ **L2: Windows Server 2025** (差分ディスク・冪等・実機検証)
- ✅ **L2: Ubuntu 24.04** (cloud-init で hostname/静的IP/SSH・実機検証)
- ✅ **L2: AD フォレスト + ドメイン参加** (L1踏み台 PowerShell Direct・実機検証)
- ✅ **bootstrap.ps1 一発再現** (L1→L2→AD を一括・冪等)
- 🚧 クラスタ + S2D (ロール足場) / Azure Local (別管理ロールで OSS ラップ) / GUI

進捗の詳細は [`plan.md`](plan.md) を参照。

---

## ライセンス

[Apache License 2.0](LICENSE)
