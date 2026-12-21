# lab

Lightweight, zero-dependency Python 3 CLI for managing Proxmox VMs across `pve1`, `pve2`, and `pve3` over SSH.

## Design
- **Single source of truth:** Proxmox VM config itself — native `tags` for labels, native `description` for notes, live resources via `pvesh get /cluster/resources --type vm --output-format json`, and live IPv4 via `qemu-guest-agent`.
- **Standalone & clustered:** Queries reachable nodes in parallel, quietly skips offline nodes, and deduplicates by `(node, vmid)` once nodes are clustered.

## Setup
```bash
chmod +x lab
ln -sf "$(pwd)/lab" ~/.local/bin/lab
```

Add to `~/.ssh/config`:
```
Host pve1 pve2 pve3
  User root
```

## Commands
- `lab ls [--tag T] [--node N] [--all] [--ips] [--json]`
- `lab info <target> [--json]`
- `lab new <name> [--node pve1] [--template 9000] [--cores 4] [--ram 8G] [--disk 60G] [--tags a,b] [--note "..."]`
- `lab ssh <target> [--user calvin] [-- cmd...]`
- `lab tag <target> [+a | -b | a,b]`
- `lab note <target> ["text" | --clear]`
- `lab start|stop|reboot <target>`
- `lab snap <target> [ls | create <name> | rollback <name> | rm <name>]`
- `lab rm <target> [--force]`

## Tests
```bash
python3 -m unittest discover -v
```
