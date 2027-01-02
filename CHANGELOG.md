# Changelog

## 0.8.0 - 2027-01-02

- `lab machine authorize nas` puts the SSH key of a Linux machine on every Proxmox node, or on the one in
  `--node`, so that the machine can log in there. It asks first, makes `ssh pve1` work on
  the machine, and tries it.
- `lab provision` warns if a Linux machine cannot reach the Proxmox nodes or look up their names, and
  says so if Tailscale there ignores shared networks.

## 0.7.0 - 2026-12-30

- `lab machine add` puts your SSH key on the machine if it is not there yet, asking for your password
  there, as `lab bootstrap` does for nodes. If you do not say which user to log in as, it asks.

## 0.6.0 - 2026-12-30

- `lab shutdown` turns off every Proxmox node, and `lab reboot` without a name restarts them. Both
  list what is running, ask you to type `yes`, and shut down all VMs and containers cleanly first.
  If one does not shut down, every node stays on. `lab reboot` starts again what was running.
- `echo hi | lab ssh web -- cat` works: what you pipe to a command on a VM reaches it. Before, `lab`
  lost it while it looked up the VM's address.

## 0.5.0 - 2026-12-26

- `lab --cli` prints a guide for AI agents: how to use `lab` and set it up, what is configured on
  this computer, and what to ask you before doing.
- `lab --help` groups the commands by task. The help of each command says what it does, explains
  every argument and has examples.
- `lab keys setup` without a terminal says so, and no longer ends with a Python error.

## 0.4.2 - 2026-12-26

- Security: `lab cp` from or to a VM no longer lets the shell there run what is between
  backticks in a file name. It happened when your computer has rsync 3.2.4 to 3.2.7, such as
  the 3.2.7 of Ubuntu 24.04. The rsync in macOS was not affected.

## 0.4.1 - 2026-12-26

- `lab snap web rollback` tells you when the VM is off afterwards, and how to start it.
- The log no longer has a warning about a failed connection for each time `lab` asks a VM that
  is still starting for its address.
- Install with Homebrew: `brew install cgrunewald/tap/sr cgrunewald/tap/homelab-cli`.

## 0.4.0 - 2026-12-26

### Before you upgrade

- `nodes`, `vm_user` and `default_node` have no built-in values any more. Run `lab init`, or
  set them in `~/.config/lab/config.json`. Without `vm_user`, your local username is used.
- GitHub, Claude and Codex logins are now optional and off by default. To keep them all, set
  `"provision": ["github", "claude", "codex"]`. VMs that have a login keep it either way.
- A setting with a wrong type or value is now an error that names it. An unknown setting gives
  a warning.

### Added

- `lab init` asks for the basics, checks the nodes and writes the configuration file. With
  options and `--yes` it works in scripts.
- `lab load` shows the current CPU load, RAM and disk use of VMs and machines. `lab info` shows
  them for one.
- `lab` runs on Linux computers as well as macOS.
- `secret_store` chooses where tokens and secrets are kept: `keychain` (macOS), `secret-tool`
  (a Linux keyring) or `file` (not encrypted). The default, `auto`, is the Keychain on macOS,
  as before, and `secret-tool` elsewhere.
- Settings for the ZFS pool (`pool`), the network (`bridge`, `vlan`) and the size of new images
  (`vm_cores`, `vm_ram`, `vm_disk`).
- A log of commands, steps, warnings and errors in `~/.local/state/lab/lab.log`, without prompts,
  notes or secrets. `"log"` can be `info`, `debug` or `off`.
- `lab` works without nodes, for Linux machines only.
- `"domain": null` is for networks whose DNS does not know VMs. `lab` then uses addresses.

### Changed

- If the router does not learn a VM's name, provisioning gives you the address and no longer
  counts as incomplete.
- Tools are installed on a VM even if `gh` is signed out on your computer.
- `lab keys setup` offers a Claude login named `main`, and a Codex login, also when `sr` is not
  installed or knows no accounts.
- A locked Keychain is reported as an error, not as a missing login.
- A missing program, such as `gh` or `rsync`, is named in the error.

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
