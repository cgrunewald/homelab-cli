# Configuration

`lab init` asks for the basics and writes `~/.config/lab/config.json`. Run it again to
change them. For the other settings, edit the file:

```json
{
  "nodes": ["pve1", "pve2"],
  "vm_user": "me",
  "domain": "home.arpa",
  "vm_ram": "4G"
}
```

In a script, give `lab init` the answers. What you leave out stays as it is, and `none`
means no value:

```bash
lab init --nodes pve1,pve2 --vm-user me --domain none --provision none --yes
```

`--nodes` and `--provision` replace the whole list. They do not add to it.

If nodes do not answer, `lab init` says so and saves anyway. An unknown key gives a
warning and is ignored. A wrong value is an error that names the key.

## Settings

A size is text such as `"8G"` or `"8192M"`.

### Nodes and users

| Key | Type | Default | Meaning |
|---|---|---|---|
| `nodes` | list of names | `[]` | Proxmox nodes, by their own names |
| `ssh_user` | text or null | `null` | SSH user for nodes. It must be root there. `null` leaves it to `~/.ssh/config` |
| `vm_user` | text or null | `null` | login user on VMs. `null` is your local username |
| `default_node` | text or null | `null` | wins ties when `lab new` picks a node, and is where `lab image build` builds |
| `connect_timeout` | whole number | `2` | seconds to wait for a node to answer |
| `domain` | text or null | `"lan"` | what your router's DNS puts after VM names. `null`: use IP addresses. See [networking](networking.md) |

### Images and new VMs

| Key | Type | Default | Meaning |
|---|---|---|---|
| `vm_cores` | whole number | `4` | CPU cores |
| `vm_ram` | size | `"8G"` | RAM, 512M or more |
| `vm_disk` | size | `"60G"` | disk, 12G or more |
| `bridge` | text | `"vmbr0"` | network bridge on the node |
| `vlan` | 1 to 4094, or null | `null` | VLAN tag |
| `ssh_pubkeys` | list of files | `["~/.ssh/id_ed25519.pub"]` | public keys that may log in to VMs. `lab bootstrap` gives the first to a node |
| `image_url` | URL | `"https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img"` | the cloud image to start from |
| `image_packages` | list of names | `["qemu-guest-agent", "git", "gh", "curl", "jq", "ripgrep", "tmux", "unzip", "xz-utils", "build-essential", "python3-venv", "docker.io", "rsync"]` | Ubuntu packages to add. Keep `qemu-guest-agent`, which `lab` needs |
| `node_major` | whole number | `24` | Node.js major version |
| `default_template` | VMID | `9000` | template to clone on a node without a lab image, and the VMID `lab bootstrap` gives its image |
| `pool` | text | `"tank"` | the ZFS pool that `lab bootstrap` makes or uses |

### Limits

| Key | Type | Default | Meaning |
|---|---|---|---|
| `reserve_ram` | size | `"10G"` | RAM kept for Proxmox and its disk cache |
| `ram_ratio` | number | `1.0` | RAM promised to running VMs, divided by the RAM left after the reserve |
| `cpu_ratio` | number | `4.0` | cores promised to running VMs, per CPU thread |
| `disk_warn` | percent | `80` | warn when the storage is this full |
| `disk_max` | percent | `90` | refuse when the storage is this full |

### Logins and secrets

| Key | Type | Default | Meaning |
|---|---|---|---|
| `provision` | list | `[]` | logins to copy to VMs and machines: any of `github`, `claude`, `codex`. Read [security](security.md) first |
| `share_codex` | true or false | `true` | VMs share one Codex login. `false` gives each its own |
| `secret_store` | text | `"auto"` | where secrets are kept on your computer: `auto`, `keychain`, `secret-tool` or `file`. See below |

The settings under "Images and new VMs" count when an image is built or a node is
bootstrapped. Existing images and VMs keep what they have. `lab` also logs in to
existing VMs as `vm_user`. If you change it, use `lab ssh web --user me` for VMs made
before.

### Log

| Key | Type | Default | Meaning |
|---|---|---|---|
| `log` | text | `"info"` | what goes to the [log file](#the-log): `info`, `debug` (every SSH call too) or `off` |

## Environment variables and options

Later ones win: defaults, the file, environment variables, options.

| Variable | Option | Meaning |
|---|---|---|
| `LAB_NODES` | `--nodes` | nodes, separated by commas |
| `LAB_SSH_USER` | `--ssh-user` | SSH user for nodes. Empty means none |
| `LAB_VM_USER` | none | login user on VMs |
| `LAB_CONFIG` | none | path of the config file. The other files in its directory move with it |
| `NO_COLOR` | none | no colors in the output |

The options go before the command, as in `lab --nodes pve1 ls`. `-v` there shows the SSH
commands and the nodes that were skipped. `lab init` changes the file only and ignores
the first three variables.

## Where secrets are kept

`secret_store` decides where your computer keeps the GitHub and Claude tokens for VMs,
and the values of `lab secrets`:

| Value | Where |
|---|---|
| `auto` | the Keychain on macOS, `secret-tool` elsewhere. Never `file` |
| `keychain` | the macOS Keychain |
| `secret-tool` | the keyring of a Linux desktop, such as GNOME Keyring. Install `libsecret-tools` (Debian, Ubuntu) or `libsecret` |
| `file` | files that only your user can read. **They are not encrypted** |

A Linux computer without a desktop usually has no keyring, so there `file` is the
choice. If the store is missing or locked, `lab` stops with an error. It never falls
back to files by itself.

Codex logins are always files that are not encrypted, whatever you choose here, because
they change and have to be compared.

Changing `secret_store` does not move what is saved. Add the logins and secrets again.

## Files on your computer

In `~/.config/lab`. `lab` writes them so that only your user can read them:

| File | Holds |
|---|---|
| `config.json` | the settings |
| `nodes.json` | where each node last answered and which VMs it had |
| `machines.json` | your [Linux machines](machines.md) and their host keys |
| `agents.json` | which VM or machine has which [agent session](agents.md) |
| `keys/index.json` | names of logins and secrets, and who has them. No values |
| `keys/codex/` | Codex logins |
| `keys/secrets/` | tokens and secrets, only with `"secret_store": "file"` |

Copy `machines.json` and `keys/` when you move to another computer: nothing else can
restore them. Values in a Keychain or keyring do not come along, so add those again.

Elsewhere:

- `~/.cache/lab` holds VM names and addresses for tab completion, and a lock. You can
  delete it. `XDG_CACHE_HOME` moves it.
- `~/.local/state/lab/lab.log` is the [log](#the-log). `XDG_STATE_HOME` moves it.
- `lab completion fish --install` writes
  `~/.local/share/fish/vendor_completions.d/lab.fish`. `XDG_DATA_HOME` moves it.
- `lab bootstrap` can add a node to `~/.ssh/known_hosts` and `~/.ssh/config`.

## The log

When something went wrong, look in `~/.local/state/lab/lab.log`:

```
2026-01-15T09:30:12+0100 [4242] INFO lab 0.4.0: provision target=web
2026-01-15T09:30:14+0100 [4242] INFO web: installing tools
2026-01-15T09:30:51+0100 [4242] WARNING gh is not installed on this computer
2026-01-15T09:30:55+0100 [4242] INFO provision: exit 1 after 43.2s
```

It has each command with its steps, warnings, errors, failed connections, exit code and
duration. The number in brackets tells commands apart that ran at the same time. With
`"log": "debug"` it also has every SSH call, with the time it took.

Prompts, notes, the commands you run on VMs and the values of secrets are left out, and
tokens in error messages are replaced by `***`. Names of nodes, VMs and files can be in it,
so read it before you share it. Only your user can read the file. At 1 MB it becomes
`lab.log.1`, which replaces the one before. Tab completion is not logged.
