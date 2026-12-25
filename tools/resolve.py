#!/usr/bin/env python3
"""
resolve.py - Nested Hyper-V 宣言設定の検証 + 展開エンジン (resolver)

L1 ファイルと L2 ファイルを読み、
  1. JSON Schema で構文検証 (fail-fast)
  2. 継承 (L1.l2_defaults < L2.defaults < group < overrides) を適用
  3. count / ip_from の連番、data_disks 糖衣、DNS 自動補完を展開
  4. 意味検証 (IP のサブネット内判定 / 名前重複 / IP 重複 / クラスタ整合)
して、フラットな「確定モデル」を JSON で出力する。

このスクリプトは制御 VM 内 (Ansible の入力生成) でも、
ホスト上の bootstrap.ps1 -DryRun でも同一ロジックとして使われる。

依存: pyyaml, jsonschema (いずれも標準的なラボイメージ / 本リポジトリ前提に同梱)

使い方:
  python resolve.py --l1 l1/standard-host.yml --l2 l2/fileserver-s2d.yml
  python resolve.py --l1 ... --l2 ... --validate-only
  python resolve.py --l1 ... --l2 ... --out build/resolved.json
"""
import argparse
import copy
import ipaddress
import json
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("ERROR: pyyaml がありません。'pip install pyyaml' を実行してください。")
try:
    import jsonschema
except ImportError:
    sys.exit("ERROR: jsonschema がありません。'pip install jsonschema' を実行してください。")

REPO = Path(__file__).resolve().parent.parent
SCHEMA_DIR = REPO / "schema"

# 既定値
DEFAULT_OS_DISK_GB = 80
# language も継承対象 (L1.l2_defaults < L2.defaults < group < overrides)
INHERITABLE = (
    "cpu", "memory_gb", "os", "generation", "domain_join", "disk_gb",
    "language", "features", "applications", "arc", "dns", "windows_update",
    "kerberos_client", "block_direct_kdc", "ntlm_audit", "kerberos_debug", "smb_share",
)

# L2 が名前解決に使う既定 DNS。ドメインがある構成では DC を使うのでここには来ない。
# ドメイン無し構成では L1 (ゲートウェイ) は DNS サーバーではないため、明示的な既定が要る
# (Linux の cloud-init シードも同じ既定を使う)。宣言の dns: で上書きできる。
DEFAULT_L2_DNS = ["1.1.1.1", "8.8.8.8"]

# Azure Arc エージェント配布物の既定 URL。版を固定したい場合は L2 宣言の
# azure_arc.agent.* で差し替える (原則②: 決定性はカタログ/宣言側で担保)。
ARC_AGENT_DEFAULTS = {
    "windows_msi_url": "https://aka.ms/AzureConnectedMachineAgent",
    "linux_install_script_url": "https://aka.ms/azcmagent",
}

# L0 の制御ネットワーク。WinNAT は 1 ホストに 1 つの NAT プレフィックスしか持てない (KB/0035) ため、
# lab_id 付きのラボは /16 の NAT を共有し、その中の /24 を 1 つずつ使う。lab_id 無しは従来どおり .0。
CTRL_NAT_PREFIX = ipaddress.ip_network("10.20.0.0/16")
DEFAULT_CTRL_SUBNET = ipaddress.ip_network("10.20.0.0/24")
# 10 文字まで: ホストのローカルユーザー名 "nestedlab-<lab_id>" が Windows の上限 20 文字に収まる長さ。
LAB_ID_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,8}[a-z0-9])?")
# lab_id 無しのラボが build/ 直下で使っているディレクトリ名
RESERVED_LAB_IDS = {"ssh", "seeds"}

LINUX_RE = re.compile(r"ubuntu|debian|linux|rocky|alma", re.I)


def is_windows_client_os(os_name):
    return str(os_name or "").lower().startswith("windows_11")


def is_linux_os(os_name):
    return bool(LINUX_RE.search(os_name or ""))


def load_images_catalog():
    """assets/images.yml を読み、言語カタログ等を返す (無ければ空)。"""
    p = REPO / "assets" / "images.yml"
    if not p.is_file():
        return {}
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return {}


class ConfigError(Exception):
    pass


def load_yaml(path):
    p = Path(path)
    if not p.is_file():
        raise ConfigError(f"ファイルが見つかりません: {path}")
    try:
        with p.open(encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        raise ConfigError(f"YAML パースに失敗しました ({path}): {e}")
    if not isinstance(data, dict):
        raise ConfigError(f"トップレベルはマップである必要があります: {path}")
    return data


def load_schema(name):
    return json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))


def validate_schema(data, schema_name, label):
    schema = load_schema(schema_name)
    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    if errors:
        msgs = []
        for e in errors:
            loc = "/".join(str(x) for x in e.path) or "(root)"
            msgs.append(f"  [{label}] {loc}: {e.message}")
        raise ConfigError("スキーマ検証エラー:\n" + "\n".join(msgs))


def deep_merge(base, over):
    """over を base に深いマージ。リストは置換 (より具体的な層が丸ごと上書き)。"""
    result = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


def pick(d, keys):
    return {k: d[k] for k in keys if k in d}


def resolve_dns(spec, dns_default):
    """VM の DNS を決める。宣言 (dns) > ドメイン参加時の DC > 既定 (公開リゾルバ)。

    戻り値は必ずリスト。ゲートウェイは DNS サーバーではないため使わない
    (ドメイン無し構成で名前解決ができず、パッケージ取得や Azure Arc の登録が失敗する)。
    """
    declared = spec.get("dns")
    if declared:
        return [declared] if isinstance(declared, str) else list(declared)
    if spec.get("domain_join") and dns_default:
        return [dns_default]
    return list(DEFAULT_L2_DNS)


def check_lab_id(lab_id):
    if not LAB_ID_RE.fullmatch(lab_id):
        raise ConfigError(
            f"lab_id '{lab_id}' は使えません。英小文字・数字・ハイフンで 10 文字以内 (先頭と末尾は英数字) にしてください。"
        )
    if lab_id in RESERVED_LAB_IDS:
        raise ConfigError(f"lab_id '{lab_id}' は build/ の既存ディレクトリ名と衝突するため使えません。")


def recorded_ctrl_subnets(build_root):
    """build/<lab_id>/resolved.json に記録済みの制御サブネットを {lab_id: network} で返す。"""
    found = {}
    for path in sorted(Path(build_root).glob("*/resolved.json")):
        try:
            lab = json.loads(path.read_text(encoding="utf-8"))["lab"]
            found[path.parent.name] = ipaddress.ip_network(lab["ctrl_subnet"])
        except (ValueError, KeyError, TypeError) as e:
            # 読めないまま割り当てると、使用中のサブネットを二重に渡しうる
            raise ConfigError(f"既存ラボの制御サブネットを読めません ({path}): {e}")
    return found


def allocate_ctrl_subnet(lab_id, build_root, avoid=(), requested=None):
    """ラボの制御サブネット (/24) を決める。指定 > 前回の割り当て > 空いている最小の番号。"""
    recorded = recorded_ctrl_subnets(build_root)
    own = recorded.pop(lab_id, None)
    try:
        used = list(recorded.values()) + [ipaddress.ip_network(a, strict=False) for a in avoid]
        wanted = ipaddress.ip_network(requested) if requested else own
    except ValueError as e:
        raise ConfigError(f"サブネットの指定が不正です: {e}")

    def conflict(net):
        return next((u for u in used if net.overlaps(u)), None)

    if wanted:
        if wanted.prefixlen != 24 or not wanted.subnet_of(CTRL_NAT_PREFIX) or wanted == DEFAULT_CTRL_SUBNET:
            raise ConfigError(
                f"制御サブネット {wanted} は使えません。{CTRL_NAT_PREFIX} の中の /24 "
                f"({DEFAULT_CTRL_SUBNET} は lab_id 無しのラボ用) を指定してください。"
            )
        hit = conflict(wanted)
        # 前回の番号が別のラボに使われていたら振り直す (自分のスイッチが残っていれば requested で来る)
        if hit and requested:
            raise ConfigError(f"制御サブネット {wanted} は使用中のネットワーク {hit} と重なっています。")
        if not hit:
            return wanted

    for net in CTRL_NAT_PREFIX.subnets(new_prefix=24):
        if net != DEFAULT_CTRL_SUBNET and not conflict(net):
            return net
    raise ConfigError(f"{CTRL_NAT_PREFIX} に空いている /24 がありません。")


def make_lab(lab_id=None, ctrl_subnet=DEFAULT_CTRL_SUBNET):
    """L0 上でラボごとに分ける名前とアドレス。スクリプトは Get-LabContext でこれを読む。"""
    prefix = f"{lab_id}-" if lab_id else ""
    return {
        "id": lab_id,
        "control_node": f"{prefix}nested-lab-ctrl",
        "ctrl_switch": f"{prefix}CtrlNAT",
        "ctrl_subnet": str(ctrl_subnet),
        "host_ip": str(ctrl_subnet[1]),
        "control_ip": str(ctrl_subnet[10]),
        "l1_ip": str(ctrl_subnet[20]),
        "service_user": f"nestedlab-{lab_id}" if lab_id else "nestedlab-svc",
    }


def make_disks(spec, data_disks):
    disks = [{"role": "os", "size_gb": spec.get("disk_gb", DEFAULT_OS_DISK_GB)}]
    if data_disks:
        for _ in range(data_disks["count"]):
            disks.append({"role": "data", "size_gb": data_disks["size_gb"]})
    return disks


def resolve(l1, l2, lab=None):
    lab = lab or make_lab()
    l1h = l1["l1_host"]
    nat = l1h["network"]["nat"]
    switch = nat["switch"]
    gw = nat["host_ip"]
    subnet = ipaddress.ip_network(nat["subnet"], strict=False)

    # 言語カタログ (L2 ゲストの言語選択用)。L1 は常に en-us 固定。
    imgcat = load_images_catalog()
    wl = imgcat.get("windows_languages", {}) or {}
    win_catalog = wl.get("catalog", {}) or {}
    default_lang = wl.get("default", "en-us")
    fwlink = wl.get("fwlink", "https://go.microsoft.com/fwlink/?linkid=2345828&clcid={clcid}&culture={culture}&country={country}")
    win_img = (imgcat.get("images", {}) or {}).get("win2025-golden", {}) or {}
    golden_pattern = win_img.get("golden_pattern", "win2025-golden-{lang}.vhdx")
    iso_pattern = win_img.get("iso_pattern", "windows-server-2025-{lang}.iso")
    client_img = (imgcat.get("images", {}) or {}).get("win11-golden", {}) or {}
    linux_locales = imgcat.get("linux_locales", {}) or {}
    ubuntu_basename = "ubuntu2404-cloudimg.vhdx"
    L1_LANG = "en-us"   # ホスト(1段目)は安定性のため英語固定

    base = deep_merge(l1h.get("l2_defaults", {}), l2.get("defaults", {}))

    domain = l2.get("domain")
    dns_default = None
    if domain and domain.get("controllers"):
        dns_default = domain["controllers"][0]["ip"]

    # --- Azure Arc (任意) ---
    # 接続先 (サブスクリプション/リソースグループ/リージョン) は L2 宣言に 1 か所だけ書く。
    # 各 VM は arc: true/false で参加を選ぶ。資格情報 (サービスプリンシパル) は宣言に書かず、
    # 非追跡の build/arc-cred.json か bootstrap の引数で渡す (secrets をリポジトリに置かない)。
    kerberos = copy.deepcopy(l2.get("kerberos")) if l2.get("kerberos") else None
    if kerberos:
        kerberos["kdc_proxy"].setdefault("port", 443)
    azure_arc = copy.deepcopy(l2.get("azure_arc")) if l2.get("azure_arc") else None
    if azure_arc:
        agent = dict(ARC_AGENT_DEFAULTS)
        agent.update(azure_arc.get("agent") or {})
        azure_arc["agent"] = agent
        azure_arc.setdefault("tags", {})

    vms = []
    clusters = []

    # --- ドメインコントローラ ---
    if domain:
        for c in domain.get("controllers", []):
            spec = deep_merge(base, pick(c, ("cpu", "memory_gb", "os")))
            spec["name"] = c["name"]
            spec["disks"] = make_disks(spec, None)
            spec["nics"] = [{"switch": switch, "ip": c["ip"], "gw": gw, "dns": "127.0.0.1"}]
            spec["domain_join"] = False
            spec["provision"] = {
                "roles": ["AD-Domain-Services", "DNS"],
                "forest": {
                    "fqdn": domain["fqdn"],
                    "netbios": domain.get("netbios"),
                    "dsrm_password": domain.get("dsrm_password"),
                },
            }
            vms.append(spec)

    # --- グループ展開 ---
    for g in l2.get("groups", []):
        prefix = g.get("name_prefix", g["name"])
        start = g.get("index_start", 1)
        width = g.get("index_width", 2)
        ip_from = ipaddress.ip_address(g["ip_from"])
        data_disks = g.get("data_disks")
        roles = g.get("roles", [])
        cluster = g.get("cluster")
        overrides = g.get("overrides", {})
        group_settings = pick(g, INHERITABLE)

        node_names = []
        for j in range(g["count"]):
            idx = start + j
            name = f"{prefix}{idx:0{width}d}"
            node_names.append(name)
            ip = str(ip_from + j)

            spec = deep_merge(base, group_settings)
            spec["name"] = name
            spec["disks"] = make_disks(spec, data_disks)
            # DNS の解決順: 宣言の dns > (ドメイン参加なら) DC > 既定 (公開リゾルバ)。
            # ゲートウェイ (L1) は DNS サーバーではないので、フォールバック先にしてはいけない。
            nic = {"switch": switch, "ip": ip, "gw": gw, "dns": resolve_dns(spec, dns_default)}
            spec["nics"] = [nic]
            prov = {"roles": list(roles)}
            if cluster:
                prov["member_of"] = cluster["name"]
            spec["provision"] = prov

            # VM 個別の低レベル上書き (エスケープハッチ)
            if name in overrides:
                spec = deep_merge(spec, overrides[name])
            vms.append(spec)

        if cluster:
            clusters.append({
                "name": cluster["name"],
                "ip": cluster["ip"],
                "nodes": node_names,
                "s2d": cluster.get("s2d", False),
                "witness": cluster.get("witness"),
                "roles": [cluster["role"]] if cluster.get("role") else [],
            })

    # --- 明示 VM (パターン A) ---
    for v in l2.get("vms", []):
        spec = deep_merge(base, v)
        # nics の switch 未指定なら NAT スイッチを補完
        for nic in spec.get("nics", []):
            nic.setdefault("switch", switch)
            nic.setdefault("gw", gw)
        vms.append(spec)

    # --- 明示クラスタ (パターン A) ---
    for c in l2.get("clusters", []):
        clusters.append({
            "name": c["name"],
            "ip": c["ip"],
            "nodes": c["nodes"],
            "s2d": (c.get("storage", {}).get("s2d", {}) or {}).get("enabled", False),
            "witness": c.get("witness"),
            "roles": c.get("roles", []),
        })

    # --- 言語 / ベースイメージファイル / ロケールを各 VM に付与 ---
    # language は INHERITABLE なので各 spec に既に入っている場合がある。未指定は既定言語。
    for vm in vms:
        lang = vm.get("language") or default_lang
        vm["language"] = lang
        vm.setdefault("features", [])   # L2 で導入する Windows 機能 (Ansible win_feature)
        vm.setdefault("applications", [])  # L2 で導入するアプリ (Ansible l2_config)
        vm["arc"] = bool(vm.get("arc", False))  # Azure Arc へオンボードするか (Ansible azure_arc)
        # Kerberos 検証ラボ用のフラグ (Ansible kerberos_kdcproxy)
        vm["kerberos_client"] = bool(vm.get("kerberos_client", False))
        vm["block_direct_kdc"] = bool(vm.get("block_direct_kdc", False))
        vm["ntlm_audit"] = bool(vm.get("ntlm_audit", False))
        vm["kerberos_debug"] = bool(vm.get("kerberos_debug", False))
        vm["windows_update"] = bool(vm.get("windows_update", False))
        if is_linux_os(vm.get("os")):
            vm["base_image_file"] = ubuntu_basename
            vm["locale"] = linux_locales.get(lang, "en_US.UTF-8")
        else:
            if lang not in win_catalog:
                raise ConfigError(
                    f"VM '{vm.get('name')}' の language '{lang}' は未対応です。"
                    f"利用可能: {', '.join(sorted(win_catalog.keys()))} "
                    f"(assets/images.yml の windows_languages.catalog に追加可)"
                )
            pattern = golden_pattern
            if is_windows_client_os(vm.get("os")):
                if vm.get("features"):
                    raise ConfigError(
                        f"VM '{vm.get('name')}': features は Windows Server 専用です (win_feature)。"
                        f"windows_11 には指定できません。"
                    )
                if vm.get("generation", 2) != 2:
                    raise ConfigError(f"VM '{vm.get('name')}': windows_11 は generation 2 が必須です。")
                pattern = client_img["golden_pattern"]
            vm["base_image_file"] = pattern.format(lang=lang)

    if domain:
        controllers = {c["name"] for c in domain.get("controllers", [])}
        for vm in vms:
            if vm.get("name") in controllers and is_windows_client_os(vm.get("os")):
                raise ConfigError(f"VM '{vm.get('name')}': ドメインコントローラーに windows_11 は使えません。")

    # L1 performs the first stage of double NAT for transparent L2 internet access.
    # Give every L2 VM a deterministic inbound management port on the L1 uplink so the
    # control VM can still reach WinRM/SSH across that NAT boundary.
    for index, vm in enumerate(vms):
        vm["management"] = {
            "external_port": 15985 + index,
            "internal_port": 22 if is_linux_os(vm.get("os")) else 5985,
        }

    # --- 整備が必要なイメージ集合 (bootstrap が DL/ビルドする) ---
    needed = {}

    def add_win(lang, client=False):
        if lang not in win_catalog:
            raise ConfigError(f"language '{lang}' は未対応です。利用可能: {', '.join(sorted(win_catalog.keys()))}")
        key = ("windows-client" if client else "windows", lang)
        if key in needed:
            return
        c = win_catalog[lang]
        image = {
            "kind": "windows",
            "language": lang,
            "label": c.get("label", lang),
            "golden_file": (client_img["golden_pattern"] if client else golden_pattern).format(lang=lang),
            "iso_name": (client_img["iso_pattern"] if client else iso_pattern).format(lang=lang),
            "iso_url": (client_img["fwlink"] if client else fwlink).format(
                clcid=c["clcid"], culture=c["culture"], country=c["country"]
            ),
        }
        if client:
            image.update(
                edition_match=client_img["edition_match"],
                unattend=client_img["unattend"],
                disk_gb=client_img["disk_gb"],
            )
        needed[key] = image

    add_win(L1_LANG)   # L1(ホスト)は常に en-us
    linux_needed = False
    for vm in vms:
        if is_linux_os(vm.get("os")):
            linux_needed = True
        else:
            add_win(vm.get("language") or default_lang, is_windows_client_os(vm.get("os")))
    images_needed = list(needed.values())
    if linux_needed:
        images_needed.append({"kind": "linux", "vhdx": ubuntu_basename})

    model = {
        "lab": lab,
        "l1": {
            # L1 は L0 上の VM なので lab_id で名前を分ける。L2 は L1 の中にあり衝突しない。
            "name": f"{lab['id']}-{l1h['name']}" if lab["id"] else l1h["name"],
            "cpu": l1h["cpu"],
            "memory_gb": l1h["memory_gb"],
            "nested": l1h.get("nested", True),
            "disk_gb": l1h.get("disk_gb", 120),
            "base_image": l1h.get("base_image"),
            # L1 は英語固定 golden を使う (ホスト言語は en-us 固定)
            "base_image_file": golden_pattern.format(lang=L1_LANG),
            "language": L1_LANG,
            "l0_switch": l1h.get("l0_switch", "Default Switch"),
            "nat": {"switch": switch, "subnet": str(subnet), "host_ip": gw},
            "management_ip": lab["l1_ip"],
        },
        "domain": domain,
        "azure_arc": azure_arc,
        "kerberos": kerberos,
        "vms": vms,
        "clusters": clusters,
        "images_needed": images_needed,
    }
    semantic_checks(model, subnet, gw)
    return model


def semantic_checks(model, subnet, gw):
    errors = []
    seen_names = {}
    seen_ips = {}
    gw_addr = ipaddress.ip_address(gw)

    for vm in model["vms"]:
        name = vm.get("name")
        if name in seen_names:
            errors.append(f"VM 名が重複しています: {name}")
        seen_names[name] = True
        for nic in vm.get("nics", []):
            ip = nic.get("ip")
            if not ip:
                continue
            addr = ipaddress.ip_address(ip)
            if addr not in subnet:
                errors.append(f"{name} の IP {ip} がサブネット {subnet} の外です")
            if addr == gw_addr:
                errors.append(f"{name} の IP {ip} が NAT ゲートウェイ {gw} と衝突しています")
            if ip in seen_ips:
                errors.append(f"IP が重複しています: {ip} ({seen_ips[ip]} と {name})")
            seen_ips[ip] = name

    # Azure Arc: 参加する VM があるのに接続先が無い (逆に接続先だけあって参加者ゼロ) を弾く。
    arc_vms = [v.get("name") for v in model["vms"] if v.get("arc")]
    if arc_vms and not model.get("azure_arc"):
        errors.append(
            "arc: true の VM ({}) がありますが、トップレベルの azure_arc (resource_group / location) が"
            "宣言されていません".format(", ".join(arc_vms))
        )
    if model.get("azure_arc") and not arc_vms:
        errors.append("azure_arc を宣言していますが、arc: true の VM が 1 台もありません")

    # Kerberos (KDC プロキシ) 検証ラボ: 宣言の食い違いを構築前に弾く。
    krb = model.get("kerberos")
    krb_clients = [v.get("name") for v in model["vms"] if v.get("kerberos_client")]
    if krb_clients and not krb:
        errors.append(
            "kerberos_client: true の VM ({}) がありますが、トップレベルの kerberos "
            "(kdc_proxy.host) が宣言されていません".format(", ".join(krb_clients))
        )
    if krb:
        if not krb_clients:
            errors.append("kerberos を宣言していますが、kerberos_client: true の VM が 1 台もありません")
        if not model.get("domain"):
            errors.append("kerberos を宣言していますが、realm の元になる domain がありません")
        by_name = {v.get("name"): v for v in model["vms"]}
        proxy_name = krb["kdc_proxy"]["host"]
        proxy = by_name.get(proxy_name)
        if proxy is None:
            errors.append(f"kerberos.kdc_proxy.host が未定義の VM {proxy_name} を指しています")
        target_name = krb.get("rdp_target")
        if target_name is not None and target_name not in by_name:
            errors.append(f"kerberos.rdp_target が未定義の VM {target_name} を指しています")
        # ワークグループのクライアントから検証する構成なので、参加済みだと検証にならない。
        for name in krb_clients:
            if by_name[name].get("domain_join"):
                errors.append(
                    f"kerberos_client の {name} がドメイン参加になっています。"
                    "非ドメイン参加からの Kerberos を検証する構成なので domain_join: false にしてください"
                )

    node_set = set(seen_names)
    for cl in model["clusters"]:
        if len(cl["nodes"]) < 2:
            errors.append(f"クラスタ {cl['name']} のノードが 2 未満です")
        for n in cl["nodes"]:
            if n not in node_set:
                errors.append(f"クラスタ {cl['name']} が未定義ノード {n} を参照しています")
        ip = cl.get("ip")
        if ip:
            addr = ipaddress.ip_address(ip)
            if addr not in subnet:
                errors.append(f"クラスタ {cl['name']} の IP {ip} がサブネット {subnet} の外です")
            if ip in seen_ips:
                errors.append(f"クラスタ IP {ip} が VM {seen_ips[ip]} と衝突しています")
            seen_ips[ip] = cl["name"]
        if cl.get("s2d"):
            for n in cl["nodes"]:
                vm = next((v for v in model["vms"] if v.get("name") == n), None)
                ndata = sum(1 for d in (vm.get("disks") or []) if d.get("role") == "data") if vm else 0
                if ndata < 1:
                    errors.append(f"S2D クラスタ {cl['name']} のノード {n} に data ディスクがありません")

    if errors:
        raise ConfigError("意味検証エラー:\n" + "\n".join("  " + e for e in errors))


def main():
    ap = argparse.ArgumentParser(description="Nested Hyper-V 設定 resolver")
    ap.add_argument("--l1", required=True, help="L1 定義ファイル")
    ap.add_argument("--l2", required=True, help="L2 定義ファイル")
    ap.add_argument("--validate-only", action="store_true", help="検証のみ (展開結果を出力しない)")
    ap.add_argument("--out", help="確定モデルの出力先 (省略時は stdout)")
    ap.add_argument("--lab-id", help="1 台のホストに複数のラボを置くときの識別子 (省略時は従来の単一ラボ)")
    ap.add_argument("--ctrl-subnet", help="lab_id のラボが使う制御サブネット (省略時は自動割り当て)")
    ap.add_argument("--avoid-subnet", action="append", default=[], help="自動割り当てで避けるサブネット (複数可)")
    ap.add_argument("--build-root", default=str(REPO / "build"), help="既存ラボの割り当てを探す場所")
    args = ap.parse_args()

    try:
        if args.ctrl_subnet and not args.lab_id:
            raise ConfigError("--ctrl-subnet は --lab-id と一緒に指定してください。")
        lab = None
        if args.lab_id:
            check_lab_id(args.lab_id)
            lab = make_lab(
                args.lab_id,
                allocate_ctrl_subnet(args.lab_id, args.build_root, args.avoid_subnet, args.ctrl_subnet),
            )
        l1 = load_yaml(args.l1)
        l2 = load_yaml(args.l2)
        validate_schema(l1, "l1.schema.json", "L1")
        validate_schema(l2, "l2.schema.json", "L2")
        model = resolve(l1, l2, lab)
    except ConfigError as e:
        print(f"NG: 設定エラー\n{e}", file=sys.stderr)
        return 2

    if args.validate_only:
        print(f"OK: 検証成功  (VM {len(model['vms'])} 台 / クラスタ {len(model['clusters'])} 個)")
        return 0

    out = json.dumps(model, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(out, encoding="utf-8")
        print(f"OK: 確定モデルを書き出しました -> {args.out}  (VM {len(model['vms'])} 台 / クラスタ {len(model['clusters'])} 個)")
    else:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
