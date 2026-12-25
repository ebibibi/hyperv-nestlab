# 0035 — WinNAT supports one internal prefix per host

## Symptom

A second lab on the same host seems to need its own switch and its own NAT (`New-NetNat`). Microsoft documents
this as unsupported:

> Since Windows (WinNAT) only supports one internal NAT subnet prefix, trying to create multiple NATs
> places the system into an unknown state.

Source: [Set up a NAT network](https://learn.microsoft.com/windows-server/virtualization/hyper-v/setup-nat-network).
This was avoided by design from the documentation. The failure was not reproduced on a real host.

## Cause

WinNAT translates one internal prefix per host. Several internal switches are fine.

## Fix

- Labs with a `lab_id` share the `NestLab-NAT` NAT (`10.20.0.0/16`), and each uses one `/24` inside it
  (`allocate_ctrl_subnet` in `tools/resolve.py`).
- `Ensure-Nat` in `scripts/HyperVLab.psm1.ps1` creates nothing when an existing NAT already covers the subnet.
  It replaces the narrow `CtrlNAT-NAT` of a lab without a `lab_id`, but stops if that NAT has static mappings.
- `Remove-NatNetwork` keeps the shared NAT while any adapter still has an address in `10.20.0.0/16`.

## Lesson

A resource the host has only one of (NAT, service user, firewall rule, `build/`) is not separated by putting an ID in
its name. Decide first what is separate, what is shared, and who cleans up the shared part last.
