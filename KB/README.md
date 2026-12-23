# KB — hyperv-nestlab 開発ナレッジベース

このディレクトリは、hyperv-nestlab を作る中で**実際にハマったポイント**を記事として書き溜める場所です。
「同じ罠に二度はまらない」ためのトラブルシュート記録であると同時に、Nested Hyper-V / Ansible /
Windows golden / S2D まわりの**汎用ノウハウ集**でもあります。

## 書き方のルール

- ハマったら**ここに記事を足す**。Claude のメモリ (`.claude/.../memory`) には書かない。
  メモリはプロジェクトの「状態・ゴール・約束ごと」専用。技術的なハマりどころは全部この KB に。
- 1 記事 = 1 つのハマり (または密接に関連する 1 群)。ファイル名は `NNNN-kebab-title.md`。
- 各記事は次の見出しで揃える:
  - **症状** — 何が起きたか (エラーメッセージは原文で)
  - **原因** — なぜ起きたか (根本原因)
  - **対策** — どう直したか (該当コミット/ファイルへの参照)
  - **教訓 / 汎用ノウハウ** — 次に活かせる一般化
- コードやファイルを指すときは `path:line` 形式で。

## 記事一覧

| # | タイトル | 一言 |
|---|---------|------|
| [0001](0001-windows-clone-crlf.md) | Windows clone の CRLF が Linux 側ファイルを壊す | `.gitattributes` で LF 固定 |
| [0002](0002-control-node-ansible-deps.md) | 制御VMには ansible-core しか入っていない | collection / pywinrm を版固定導入 |
| [0003](0003-nested-l2-reachability-router.md) | 制御VMから L2 へ届かない (ルータ化 + ルーテッド LabNAT) | NetNat をやめて L1 をルータに |
| [0004](0004-windows-golden-dism-datacenter.md) | DISM だけで golden を焼く / S2D には Datacenter 必須 | エディション選択の罠 |
| [0005](0005-multi-language-iso.md) | 言語別 ISO のダウンロード冪等性 | 冪等キーはファイル名単位で |
| [0006](0006-nested-s2d-cluster.md) | 入れ子フェイルオーバークラスタ + S2D | CredSSP 二段ホップ / cluster cmdlet の罠 |
| [0007](0007-ad-forest-adws-dns.md) | 入れ子 dcpromo は ADWS と DNS ゾーンを作り切らない | 昇格後の健全化が要る |
| [0008](0008-win-powershell-gotchas.md) | ansible win_powershell の落とし穴 | 引数は文字列 / エラー握りつぶし / ロケール |
| [0009](0009-control-vm-rootfs-resize.md) | cloud イメージの rootfs が小さすぎる | 起動前に VHD 拡張 |
| [0010](0010-build-order-hyperv-first.md) | L1 内 Hyper-V は labstore/L2 より先に入れる | `Set-VMHost`/`New-VM` の前提 |
| [0011](0011-control-vm-memory-ssh-hang.md) | 制御VMのメモリ枯渇で scp/ansible が無限ハング | 動的メモリ下限 + SSH keepalive |
| [0012](0012-l1-uplink-pick-by-mac.md) | L1 制御IPが内部スイッチ側に載って No route to host | アップリンクは MAC で一意特定 |
| [0013](0013-labstore-reattach-offline.md) | 再アタッチしたラボストアがオフラインで RAW 扱いされ失敗 | 存在判定前にオンライン化 |
| [0014](0014-rdp-firewall-locale-group.md) | RDP を開けたのに繋がらない (FW 表示グループがロケール翻訳) | 規則は `-Name` で開ける |
| [0015](0015-japanese-keyboard-layer-driver.md) | ja-JP なのに英語キーボード配列 / L1 ホスト名が未変更 | i8042prt レイヤドライバ + L1 改名 |
| [0016](0016-ps-direct-credential.md) | PowerShell Direct は -Credential 必須（非対話で無言ハング） | 資格情報待ちプロンプトでブロック |
| [0017](0017-run-ps1-with-pwsh7.md) | .ps1 は pwsh7 で実行（5.1 は文字化けでパースエラー） | UTF-8 BOMなし × cp932 |
| [0018](0018-resize-existing-vm-resources.md) | 展開済みVMの vCPU/メモリ変更（宣言値の再適用） | create-only が穴。VMオフ必須でドリフト時のみ停止→適用 |
| [0019](0019-l2-member-winrm-kerberos.md) | ドメインメンバー L2 への WinRM は Kerberos が要る（NTLM-by-IP は拒否） | 0x8009030e は鯖故障でなく認証経路。FQDN+Kerberos へ |
| [0020](0020-windows-openssh-probe-hard-timeout.md) | Windows OpenSSH readiness probe can hang forever | Bound each `ssh.exe` process, not just the outer loop |
| [0021](0021-l2-double-nat-management.md) | L2 needs double NAT for internet while control still needs inbound management | Publish deterministic WinRM/SSH ports and KDC 88 on L1 |
| [0022](0022-l1-os-disk-declaration-not-applied.md) | L1 OS disk declaration was ignored for cloned golden images | Reconcile VHDX size and extend C: through PowerShell Direct |
| [0023](0023-winget-missing-in-remote-session.md) | WinGet is missing or its source fails in remote Windows sessions | Register App Installer and the source MSIX in the current user package graph |
| [0024](0024-additional-domain-controller.md) | 追加ドメインコントローラーを足す（複製検証ができない） | 実装は先頭DCのみ昇格。追加DCは動的メモリで作る（固定は0x8007000E）。昇格後ADWS停止はKB/0007が2台目でも再発 |
| [0025](0025-domainless-l2-has-no-dns.md) | ドメイン無し構成の L2 は DNS を持たない（名前解決が全滅） | 既定はモデル側に1つ。ゲートウェイを DNS 代わりにしない |
| [0026](0026-linux-l2-differencing-disk-inherits-parent-size.md) | Linux L2 の容量が宣言どおりにならない（差分ディスクは親のサイズを継承） | 子を作る前に親を拡張する。growpart のせいで df は正常に見える |
| [0027](0027-run-bootstrap-over-ssh.md) | bootstrap を SSH 越し(非対話)で流すと無限ハング/途中で死ぬ | ssh は stdin を読む・SSHセッション終了で子が死ぬ・SYSTEMからは user配下のPythonが見えない |
| [0028](0028-kdc-proxy-needs-urlacl.md) | KDC プロキシ (KpsSvc) が「アクセスが拒否されました」(7023) で即停止 | 証明書バインドは正しくても `https://+:443/KdcProxy` の urlacl が無い。RD ゲートウェイ役割を入れないと作られない |
| [0029](0029-configure-l2-guard-skips-silently.md) | 宣言した OS 内構成が適用されない (bootstrap は成功) | 6b フェーズのガードが features しか見ておらず、applications / smb_share だけのモデルは playbook ごとスキップ |
| [0030](0030-child-domain-promotion-needs-upn-credential.md) | Workgroup からの子ドメイン昇格で資格情報検証に失敗 | NetBIOS名でなく親ドメインのUPNを使う |
| [0031](0031-capture-guest-screen-from-host.md) | ホストから L2 の画面を撮ると真っ黒 / L2 に届かない | 画面の消灯を仮想キーボードで起こす・WMI は VM を持つホスト(L1)で呼ぶ・RGB565 は LockBits で行コピー |
| [0032](0032-image-bcdboot-fails-on-host.md) | Windows 11 イメージの bcdboot がホスト上で失敗する | イメージ側が失敗したらホスト側の bcdboot で構成する |
| [0033](0033-windows-11-eval-activation-and-winrm.md) | Windows 11 評価版が 1 時間で落ち、WinRM にも届かない | 構成の最初に `slmgr /ato`、WinRM は遅延なしの自動起動にする |
| [0034](0034-win-updates-connection-refused-on-reboot.md) | `win_updates` が再起動中に接続を失って失敗する | 更新後の追加再起動を前提に、ラウンド制と `rescue` で続行する |
| [0035](0035-winnat-single-prefix-per-host.md) | WinNAT supports one internal prefix per host, so labs cannot each have a NAT | Share one wide NAT; separate only switches and subnets |
