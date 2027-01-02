# lab

![lab, spelled in rack slots and joined by one yellow cable](docs/assets/banner.svg)

`lab` manages Proxmox VMs, and other Linux machines, from your terminal over SSH.
It is for people with one or a few Proxmox nodes at home who make VMs often and want
each one ready to use.

It is one Python file with no dependencies and no server. Proxmox stays the source of
truth: tags, notes and sizes are read from it and written to it. Nodes can be
standalone or in a cluster. `lab` works with those that answer.

```
$ lab load
VMID  NAME    TYPE  NODE  STATUS   CPU LOAD  RAM         DISK        TAGS
101   web     vm    pve1  running  0.4 of 4  2.1G of 8G  11G of 60G  lab-managed
102   api-1   vm    pve2  running  2.5 of 4  5.1G of 8G  23G of 60G  dev,lab-managed
103   old-db  vm    pve2  stopped  4         8G          60G
```

## Requirements

On your computer:

- macOS or Linux (tested on macOS and Ubuntu), with Python 3.9 or newer
- OpenSSH 8.5 or newer, and an ed25519 SSH key
- `rsync`, only for `lab cp`

On each Proxmox node:

- SSH access as root, with your key and without a password
- an x86-64 CPU and internet access, to build the VM image
- storage that can hold VM disks, and DHCP on the VM network

`lab bootstrap` needs Proxmox VE 9 or newer. The other commands do not check the
version. No nodes? `lab` also works with [Linux machines](docs/machines.md) alone.

## Install

With [Homebrew](https://brew.sh), on macOS or Linux:

```bash
brew install cgrunewald/tap/sr cgrunewald/tap/homelab-cli
lab --version
```

[sr](https://github.com/cgrunewald/sr) tells `lab` which Claude accounts you have, if you turn
on Claude logins. Homebrew installs only what you name from a tap like this one, so name both.
Python and tab completion come along.

Or from a clone:

```bash
git clone https://github.com/cgrunewald/homelab-cli.git
cd homelab-cli
mkdir -p ~/.local/bin
ln -s "$(pwd)/lab" ~/.local/bin/lab
lab --version
```

`~/.local/bin` must be on your `PATH`. To update, run `git pull` in the clone.

A GitLab command-line tool is also named `lab`, and Homebrew cannot link both. If you use
it, install from a clone and give the link another name. Everything works under another name except tab completion, and messages still
say `lab`.

## Quickstart

1. **Let SSH in.** Add this to `~/.ssh/config`, with the nodes' own names. If a name does
   not resolve, give that node its own `Host` block with a `HostName` line:

   ```
   Host pve1 pve2
     User root
   ```

   Then, for each node (skip the first line if you have an ed25519 key):

   ```bash
   ssh-keygen -t ed25519
   ssh-copy-id pve1
   ssh pve1 hostname
   ```

   The last command must print `pve1` without asking anything. If your key has a
   passphrase, load it with `ssh-add` first.

2. **Configure.** `lab init` asks a few questions and checks each node:

   ```bash
   lab init
   ```

   The last question is about GitHub, Claude and Codex logins. Press Enter for none.
   Any you name are copied to every VM you provision, where **every program can use
   them as you**. `github` also adds each VM's SSH key to your GitHub account. Read
   [what is copied where](docs/security.md) before you turn one on.

3. **Build an image.** This runs a script as root on the node. It takes several minutes,
   and is needed once per node:

   ```bash
   lab image build --node pve1
   ```

   If `apt-get update` fails, or to set up a freshly installed node in one go, see
   [images and nodes](docs/images-and-nodes.md).

4. **Make a VM and use it:**

   ```bash
   lab new web
   lab ssh web
   ```

VMs get 4 cores, 8G of RAM and a 60G disk, and 10G of each node's RAM is kept for
Proxmox. On a node with less than 18G, lower `vm_ram` or `reserve_ram` in the
[configuration](docs/configuration.md) before you build the image.

## Commands

`lab --help` lists the commands, and `lab <command> --help` the options, with examples.

For AI agents that run on your computer, `lab --cli` prints a guide: how to use `lab`, how to
set it up, what is configured now, and when to ask you first. Add this to your `AGENTS.md` or
`CLAUDE.md`:

```
Before you use the `lab` command, run `lab --cli` and follow it.
```

| Task | Commands |
|---|---|
| Set up | `lab init`, `lab bootstrap`, `lab image build`, `lab image ls`, `lab completion` |
| Look | `lab ls`, `lab load`, `lab info`, `lab nodes` |
| Make and change VMs | `lab new`, `lab resize`, `lab snap`, `lab rm` |
| Power | `lab start`, `lab stop`, `lab reboot`, `lab shutdown` |
| Label | `lab tag`, `lab note` |
| Work on them | `lab ssh`, `lab run`, `lab cp`, `lab desktop` |
| Tools and logins | `lab provision`, `lab upgrade`, `lab keys`, `lab secrets` |
| Other Linux machines | `lab machine ls`, `lab machine add`, `lab machine authorize`, `lab machine rm` |
| Claude and Codex sessions | `lab agent start`, `lab agent ls`, `lab agent events`, `lab agent send`, `lab agent wait`, `lab agent stop`, `lab agent rm` |

A VM is named by its name or its VMID.

If you turn on Claude or Codex logins, `lab` also installs
[sr](https://github.com/cgrunewald/sr) on the VM. It is a separate MIT-licensed tool
that runs Claude Code and Codex across accounts.

## Documentation

- [Everyday use](docs/vms.md): list, resize, snapshot, connect, copy, tab completion
- [Configuration](docs/configuration.md): every setting, environment variables, files
- [Images and nodes](docs/images-and-nodes.md): VM images, new nodes, placement and limits
- [Provisioning](docs/provisioning.md): tools, logins and secrets on VMs
- [Linux machines](docs/machines.md) that are not VMs
- [Agents](docs/agents.md): Claude and Codex sessions that outlive your connection
- [Networking](docs/networking.md): names, DNS, and use away from home
- [Desktop](docs/desktop.md): a graphical desktop on a VM
- [Security](docs/security.md): what runs as root, what is copied, what `lab rm` undoes

To report a security problem, see [SECURITY.md](SECURITY.md). To help, see
[CONTRIBUTING.md](CONTRIBUTING.md). Changes are in [CHANGELOG.md](CHANGELOG.md).
License: [MIT](LICENSE).
