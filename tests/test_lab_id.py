"""Several labs on one host (lab_id): names, subnets, the shared NAT and cleanup.

Hyper-V itself needs a real host. The scripts run whole under pwsh here, against stubbed
Hyper-V/NetNat cmdlets that keep their state in memory.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import resolve  # noqa: E402

PWSH = shutil.which("pwsh")
needs_pwsh = pytest.mark.skipif(not PWSH, reason="pwsh not installed")


def model_for(lab=None):
    return resolve.resolve(
        resolve.load_yaml(REPO / "l1" / "standard-host.yml"),
        resolve.load_yaml(REPO / "l2" / "minimal-windows.yml"),
        lab,
    )


def record(build, lab_id, subnet):
    (build / lab_id).mkdir(parents=True)
    lab = resolve.make_lab(lab_id, resolve.ipaddress.ip_network(subnet))
    (build / lab_id / "resolved.json").write_text(json.dumps(model_for(lab)), encoding="utf-8")


def test_without_lab_id_everything_keeps_its_name():
    model = model_for()
    assert model["l1"]["name"] == "nested-lab-01"
    assert model["l1"]["management_ip"] == "10.20.0.20"
    assert model["lab"] == {
        "id": None, "control_node": "nested-lab-ctrl", "ctrl_switch": "CtrlNAT",
        "ctrl_subnet": "10.20.0.0/24", "host_ip": "10.20.0.1", "control_ip": "10.20.0.10",
        "l1_ip": "10.20.0.20", "service_user": "nestedlab-svc",
    }


def test_lab_id_separates_every_l0_name():
    default, lab2 = model_for(), model_for(resolve.make_lab("lab2", resolve.ipaddress.ip_network("10.20.1.0/24")))
    assert lab2["l1"]["name"] == "lab2-nested-lab-01"
    assert lab2["l1"]["management_ip"] == "10.20.1.20"
    for key, value in default["lab"].items():
        assert lab2["lab"][key] != value, key
    # L2 VMs live inside their own L1, so their names and addresses may repeat
    assert [v["name"] for v in lab2["vms"]] == [v["name"] for v in default["vms"]]


def test_subnets_do_not_overlap_and_stay_with_their_lab(tmp_path):
    allocate = resolve.allocate_ctrl_subnet
    assert str(allocate("lab2", tmp_path)) == "10.20.1.0/24"
    record(tmp_path, "lab2", "10.20.1.0/24")
    assert str(allocate("lab3", tmp_path)) == "10.20.2.0/24"
    assert str(allocate("lab2", tmp_path)) == "10.20.1.0/24"
    # Addresses the host already uses, e.g. a lab built from another clone
    assert str(allocate("lab3", tmp_path, avoid=["10.20.2.1/24", "192.168.1.5/24"])) == "10.20.3.0/24"
    with pytest.raises(resolve.ConfigError, match="重なって"):
        allocate("lab3", tmp_path, requested="10.20.1.0/24")
    for bad in ("10.20.0.0/24", "10.99.0.0/24", "10.20.0.0/16"):
        with pytest.raises(resolve.ConfigError):
            allocate("lab3", tmp_path, requested=bad)


def test_unreadable_lab_stops_allocation(tmp_path):
    (tmp_path / "lab2").mkdir()
    (tmp_path / "lab2" / "resolved.json").write_text("{", encoding="utf-8")
    with pytest.raises(resolve.ConfigError, match="lab2"):
        resolve.allocate_ctrl_subnet("lab3", tmp_path)


BAD_IDS = ["", "Lab2", "-a", "a-", "a_b", "../x", "elevenchars", "ssh", "seeds", "a\n"]


@pytest.mark.parametrize("lab_id", BAD_IDS)
def test_resolver_rejects_bad_lab_ids(lab_id):
    with pytest.raises(resolve.ConfigError):
        resolve.check_lab_id(lab_id)


STUBS = r"""
$global:nats = @{}; $global:addresses = @{}; $global:switches = @{}; $global:mappings = @{}
function Get-NetNat { param($Name) $global:nats.GetEnumerator() | Where-Object { -not $Name -or $_.Key -eq $Name } |
    ForEach-Object { [pscustomobject]@{ Name = $_.Key; InternalIPInterfaceAddressPrefix = $_.Value } } }
function New-NetNat { param($Name, $InternalIPInterfaceAddressPrefix)
    if ($global:nats.Count) { throw 'WinNAT supports one prefix per host' }
    $global:nats[$Name] = $InternalIPInterfaceAddressPrefix }
function Remove-NetNat { param($Name, [switch]$Confirm) $global:nats.Remove($Name) }
function Get-NetNatStaticMapping { param($NatName) $global:mappings[$NatName] }
function Get-VMSwitch { param($Name) if ($global:switches[$Name]) { $Name } }
function New-VMSwitch { param($Name, $SwitchType) $global:switches[$Name] = $true }
function Remove-VMSwitch { param($Name, [switch]$Force) $global:switches.Remove($Name); $global:addresses.Remove("vEthernet ($Name)") }
function Get-NetIPAddress { param($InterfaceAlias, $AddressFamily) $global:addresses.GetEnumerator() |
    Where-Object { -not $InterfaceAlias -or $_.Key -eq $InterfaceAlias } | ForEach-Object {
        [pscustomobject]@{ InterfaceAlias = $_.Key; IPAddress = $_.Value; PrefixLength = 24; PrefixOrigin = 'Manual' } } }
function New-NetIPAddress { param($InterfaceAlias, $IPAddress, $PrefixLength) $global:addresses[$InterfaceAlias] = $IPAddress }
function Lab($id, $net) { [pscustomobject]@{ id = $id; ctrl_switch = $(if ($id) { "$id-CtrlNAT" } else { 'CtrlNAT' })
    ctrl_subnet = "$net.0/24"; host_ip = "$net.1" } }
"""


def pwsh(script, **kwargs):
    return subprocess.run([PWSH, "-NoProfile", "-Command", "$ErrorActionPreference='Stop';" + script],
                          capture_output=True, text=True, encoding="utf-8", timeout=120, **kwargs)


def run_network(script):
    out = pwsh(f". '{REPO}/scripts/HyperVLab.psm1.ps1'\n{STUBS}\n{script}\n"
               "'@@' + (@{ nats = $global:nats; switches = @($global:switches.Keys | Sort-Object) } | ConvertTo-Json -Compress)")
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.split("@@")[-1])


@needs_pwsh
def test_labs_share_one_nat_and_the_last_one_removes_it():
    build = ("[void](Ensure-ControlNetwork -Lab (Lab $null '10.20.0'));"
             "[void](Ensure-ControlNetwork -Lab (Lab 'lab2' '10.20.1'));"
             "[void](Ensure-ControlNetwork -Lab (Lab 'lab3' '10.20.2'));"
             # Re-running the first lab must not add its own NAT back
             "if (Ensure-ControlNetwork -Lab (Lab $null '10.20.0')) { throw 'not idempotent' };")
    state = run_network(build)
    assert state["nats"] == {"NestLab-NAT": "10.20.0.0/16"}
    assert state["switches"] == ["CtrlNAT", "lab2-CtrlNAT", "lab3-CtrlNAT"]

    remove = build + "[void](Remove-NatNetwork -SwitchName 'lab2-CtrlNAT');"
    state = run_network(remove)
    assert state["nats"] == {"NestLab-NAT": "10.20.0.0/16"}
    assert state["switches"] == ["CtrlNAT", "lab3-CtrlNAT"]

    state = run_network(remove + "foreach ($n in 'CtrlNAT','lab3-CtrlNAT') { [void](Remove-NatNetwork -SwitchName $n) }")
    assert state == {"nats": {}, "switches": []}


@needs_pwsh
def test_single_lab_keeps_its_own_nat():
    state = run_network("[void](Ensure-ControlNetwork -Lab (Lab $null '10.20.0'))")
    assert state["nats"] == {"CtrlNAT-NAT": "10.20.0.0/24"}


@needs_pwsh
def test_nat_with_port_forwards_is_not_replaced():
    state = run_network("[void](Ensure-ControlNetwork -Lab (Lab $null '10.20.0')); $global:mappings['CtrlNAT-NAT'] = 'x';"
                        "$stopped = $false; try { [void](Ensure-ControlNetwork -Lab (Lab 'lab2' '10.20.1')) } catch { $stopped = $true };"
                        "if (-not $stopped) { throw 'expected a refusal' }")
    assert state["nats"] == {"CtrlNAT-NAT": "10.20.0.0/24"}


@needs_pwsh
def test_scripts_and_resolver_agree_on_lab_ids():
    checks = ";".join(
        f"try {{ [void](Get-LabBuildDir -RepoRoot '/r' -LabId '{i}'); '{n}' }} catch {{}}"
        for n, i in enumerate(BAD_IDS) if i and "\n" not in i)
    out = pwsh(f". '{REPO}/scripts/HyperVLab.psm1.ps1'; {checks}; Get-LabBuildDir -RepoRoot '/r' -LabId 'lab2'")
    assert out.stdout.split() == ["/r/build/lab2"], out.stderr


@needs_pwsh
def test_every_script_parses():
    out = pwsh(f"Get-ChildItem '{REPO}' -Recurse -Filter *.ps1 | ForEach-Object {{ $e = $null;"
               "[void][Management.Automation.Language.Parser]::ParseFile($_.FullName, [ref]$null, [ref]$e);"
               "if ($e) { \"$($_.Name): $($e[0])\" } }")
    assert out.returncode == 0 and out.stdout.strip() == "", out.stdout + out.stderr


@pytest.fixture
def clone(tmp_path):
    """A copy of the repo, plus the Hyper-V module and a python that accepts Windows separators."""
    repo = tmp_path / "repo"
    shutil.copytree(REPO, repo, ignore=shutil.ignore_patterns(".git", "build", "data", "__pycache__", ".pytest_cache", "*.vhdx", "*.iso"))
    module = tmp_path / "modules" / "Hyper-V"
    module.mkdir(parents=True)
    (module / "Hyper-V.psm1").write_text(
        "function Get-VM { param($Name) if (Test-Path \"$env:VM_DIR/$Name\") { [pscustomobject]@{ Name = $Name; State = 'Off';"
        " ProcessorCount = 2; MemoryStartup = 4GB; Uptime = [TimeSpan]::Zero } } }\n"
        "function Remove-VM { param($Name, [switch]$Force) Remove-Item \"$env:VM_DIR/$Name\" }\n"
        "function Get-VMHardDiskDrive { param($VMName) }\n"
        "function Get-NetIPAddress { param($InterfaceAlias, $AddressFamily)\n"
        "  [pscustomobject]@{ InterfaceAlias = 'Ethernet'; IPAddress = '192.168.1.5'; PrefixLength = 24; PrefixOrigin = 'Dhcp' } }\n"
        "function Get-LocalUser { param($Name) [pscustomobject]@{ Name = $Name } }\n"
        "function Remove-LocalUser { param($Name) Add-Content \"$env:VM_DIR/removed-users\" $Name }\n"
        "function Remove-NetFirewallRule { param($Name) Add-Content \"$env:VM_DIR/removed-rules\" $Name }\n",
        encoding="utf-8")
    (module / "Hyper-V.psd1").write_text(
        "@{ RootModule = 'Hyper-V.psm1'; ModuleVersion = '1.0'; FunctionsToExport = @('Get-VM', 'Remove-VM',"
        " 'Get-VMHardDiskDrive', 'Get-NetIPAddress', 'Get-LocalUser', 'Remove-LocalUser', 'Remove-NetFirewallRule') }",
        encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    wrapper = bin_dir / "python"
    wrapper.write_text(f'#!/bin/bash\nexec "{sys.executable}" "${{@//\\\\//}}"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    vms = tmp_path / "vms"
    vms.mkdir()
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "VM_DIR": str(vms),
           "PSModulePath": f"{tmp_path / 'modules'}:{os.environ.get('PSModulePath', '')}"}

    def run(script, *args):
        out = subprocess.run([PWSH, "-NoProfile", "-File", str(repo / script), *args],
                             capture_output=True, text=True, encoding="utf-8", timeout=120, env=env)
        assert out.returncode == 0, out.stdout + out.stderr
        return out.stdout

    return repo, vms, run


@needs_pwsh
@pytest.mark.skipif(sys.platform == "win32", reason="the stubs are for pwsh on Linux")
def test_two_labs_are_planned_inspected_and_removed_independently(clone):
    repo, vms, run = clone
    declaration = ("-L1", "l1/standard-host.yml", "-L2", "l2/minimal-windows.yml", "-DryRun")
    run("bootstrap.ps1", *declaration)
    assert "10.20.1.0/24" in run("bootstrap.ps1", *declaration, "-LabId", "lab2")
    assert "10.20.2.0/24" in run("bootstrap.ps1", *declaration, "-LabId", "lab3")

    for lab in ("", "lab2-", "lab3-"):
        for name in ("nested-lab-01", "nested-lab-ctrl"):
            (vms / f"{lab}{name}").touch()

    status = json.loads(run("scripts/Get-LabStatus.ps1", "-LabId", "lab2"))
    assert status["lab_id"] == "lab2"
    assert [(v["name"], v["exists"]) for v in status["vms"][:2]] == [
        ("lab2-nested-lab-ctrl", True), ("lab2-nested-lab-01", True)]

    run("teardown.ps1", "-LabId", "lab2", "-IncludeBuild", "-Force")
    assert sorted(p.name for p in vms.iterdir() if p.name.startswith("lab2")) == []
    assert (vms / "removed-users").read_text().split() == ["nestedlab-lab2"]
    assert (vms / "removed-rules").read_text().split() == ["NestedLab-WinRM-HTTP-In-lab2"]
    assert not (repo / "build" / "lab2").exists()
    assert (vms / "nested-lab-01").exists() and (vms / "lab3-nested-lab-01").exists()

    # Removing the unnamed lab with its build output must not take lab3's keys and model along
    run("teardown.ps1", "-IncludeBuild", "-Force")
    assert not (vms / "nested-lab-01").exists()
    assert not (repo / "build" / "resolved.json").exists()
    assert (repo / "build" / "lab3" / "resolved.json").exists()
    assert (vms / "lab3-nested-lab-01").exists()
