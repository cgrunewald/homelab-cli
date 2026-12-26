# Changelog

## Unreleased

### Before you upgrade

- `nodes` and `vm_user` have no built-in values any more, and `default_node` is unset. Run
  `lab init`, or set them in `~/.config/lab/config.json`. Without `vm_user`, your local
  username is used.
- GitHub, Claude and Codex logins are now optional and off by default. To keep them all, set
  `"provision": ["github", "claude", "codex"]`.

### Added

- `lab init` writes the configuration file.
- `lab load` shows the current CPU load, RAM and disk use of VMs and machines.
- `lab` runs on Linux computers as well as macOS. `secret_store` chooses where secrets are kept.
- Settings for the storage pool, the network bridge and VLAN, and the size of new images.
- `lab` warns about unknown settings and refuses values of the wrong type.

## 0.3.3 - 2026-12-24

- `lab bootstrap` sets up a freshly installed Proxmox node: SSH access, a ZFS pool, package
  repositories, upgrades and the VM image. It never erases a disk.
- Nodes are also found by their DNS name or last known address, and `lab ls` says when a node
  that used to answer has stopped.

## 0.3.2 - 2026-12-22

- VMs share one Codex login by default. `--codex own` gives a VM its own, and `share_codex`
  changes the default.

## 0.3.1 - 2026-12-22

- `lab provision` installs a skill that tells Claude and Codex about the VM they run on.
- VMs register in DNS under their own name instead of the image's.

## 0.3.0 - 2026-12-22

- `lab machine` adds existing Linux machines, which work with most commands.
- `lab agent` runs Claude or Codex sessions on a VM or machine, optionally in a git worktree.
  They continue when you disconnect.
- SSH connections notice a dead network instead of hanging.

## 0.2.4 - 2026-12-22

- `lab new` picks the node with the largest share of RAM left.
- `new`, `start`, `resize` and `reboot` refuse to go past RAM, CPU and disk limits without
  `--force`.
- `lab nodes` shows the room on each node.

## 0.2.3 - 2026-12-22

- Tab completion for fish, zsh and bash, including VM names, tags and files on VMs.

## 0.2.2 - 2026-12-22

- `lab desktop` installs a desktop on a VM and opens it over SSH.

## 0.2.1 - 2026-12-21

- `lab run` runs a command on several VMs or nodes at once.
- `lab cp` copies files to, from and between VMs.
- `lab resize` changes a VM's cores, RAM or disk size.
- VMs get their own `gh` login, and `claude` and `codex` run through `sr`.
- `lab ssh` checks each VM's host key through Proxmox.

## 0.2.0 - 2026-12-21

- `lab image` builds VM images on any node.
- `lab provision` installs tools and logins on new VMs, and `lab upgrade` keeps the tools current.
- `lab keys` manages the logins given to VMs.
- `lab secrets` gives chosen VMs other credentials.

## 0.1.0 - 2026-12-21

- First version: list, create, start, stop and delete VMs on several Proxmox nodes, with tags,
  notes, snapshots and SSH.
