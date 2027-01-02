# Security

`lab` has a lot of power: it is root on your nodes, and it can copy logins to VMs. This
page says what it does with that. To report a problem, see
[SECURITY.md](../SECURITY.md).

## In short

- A login or secret on a VM can be used by **every program that runs there as you**. That
  includes agents and anything they install.
- GitHub, Claude and Codex logins are **off until you turn them on**.
- `lab` runs commands and scripts **as root on your Proxmox nodes**.
- Provisioning Claude or Codex runs **install scripts downloaded from the internet**.
- A VM is not cut off from your network. `lab` sets up no firewall.

## What is copied to a VM or machine

Always, when you provision: your git name and email. Images hold your public SSH keys.

Only if it is in [`provision`](provisioning.md#logins):

| Login | What is copied | What it allows |
|---|---|---|
| `github` | The VM's own SSH key is **added to your GitHub account**. A token goes to `~/.config/gh/hosts.yml` | Read and write every repository you can. The token from the browser sign-in has the default access of `gh`: repositories, organization membership and gists |
| `claude` | **All** Claude subscription tokens you saved with `lab keys` | Use those subscriptions, for up to a year |
| `codex` | A Codex subscription login, in `~/.codex/auth.json` | Use that ChatGPT account through Codex |

For less GitHub access, give `lab keys add github` a fine-grained token on stdin. The SSH
key still has full access to your repositories.

Only if you run `lab secrets grant`: the secrets you name. They are in memory, in files
that only your user there can read.

GitHub, Claude and Codex logins are **on the VM's disk**, so they are also in its
snapshots, backups and full clones. Secrets from `lab secrets` are not.

The user on a VM can use `sudo` without a password. So a program that runs as you there is
as good as root on that VM.

## What a VM can reach

`lab` gives a VM no key to your computer, your nodes or other VMs. But a VM is on your home
network like any other device: it can reach what your network lets it reach, and others
can reach what it serves. Put VMs on their own `vlan`, with rules in your router, if you do
not trust what runs on them.

Your SSH agent is not forwarded, unless your own `~/.ssh/config` turns forwarding on for
`lab ssh`. For `lab cp` from VM to VM, `lab` lends the sender a new key that can only write
to the target directory, only from the sender's address, for ten minutes. It is removed
after the copy.

## On your computer

Tokens and secrets are in the macOS Keychain or your Linux keyring. While that is
unlocked, programs that run as you can ask for them.

With `"secret_store": "file"` they are in plain files. **These are not encrypted.** Anyone
who can read your home directory, a backup of it or an unencrypted disk has them. Codex
logins are always kept this way, in `~/.config/lab/keys/codex/`. See
[where secrets are kept](configuration.md#where-secrets-are-kept).

Secrets are sent on stdin and do not show in process arguments. One exception: the password
of `lab desktop`, new each time, is in the link given to your VNC viewer, where other users
of your computer may see it.

## As root on nodes

Reading, by commands such as `lab ls`: `pvesh get`, and questions to the guest agent of VMs.
The guest agent runs commands as root inside a VM. `lab` uses it to read addresses, the SSH
host key, load and disk use, and to wait until the first boot is done.

Changing VMs: `qm` commands such as `clone`, `set`, `start`, `shutdown`, `snapshot`,
`rollback` and `destroy`.

Changing the node itself:

- `lab image build` installs `libguestfs-tools` if it is missing, and makes a template.
- `lab bootstrap` adds your SSH key, makes a ZFS pool on a blank disk, limits ZFS's cache,
  changes the package repositories and **upgrades every package**. It shows the plan and
  asks first, unless you pass `--yes`. See
  [a new node](images-and-nodes.md#a-new-proxmox-node).
- `lab machine authorize` adds a machine's SSH key, which makes that machine root on the node.
  It asks first, unless you pass `--yes`.

`lab run` and `lab ssh` run what you type, also on nodes.

## What it downloads

| What | From | Checked | Runs as |
|---|---|---|---|
| Claude Code install script, if `claude` is on | `claude.ai` | HTTPS only | you, on the VM or machine |
| Codex install script, if `codex` is on | `chatgpt.com` | HTTPS only | you, on the VM or machine |
| `sr`, if either is on | its GitHub releases | HTTPS, and checksums from the same release | you, on the VM or machine |
| Ubuntu image | `image_url` | HTTPS, and checksums from the same place | becomes the VM |
| Node.js | `nodejs.org` | HTTPS, and checksums from the same place | root, while the image is built |
| Google Chrome, with `lab desktop setup` | `dl.google.com` | HTTPS only | root, on the VM |

Checksums from the same place catch a broken download. They do not help if that place itself
is compromised. Each download is the newest version, not a fixed one.

Packages come from the usual repositories of Ubuntu, Debian and Proxmox.

## Host keys

- **Nodes**: SSH's normal check, with your own `~/.ssh/known_hosts`.
  `lab bootstrap` shows the fingerprint and asks.
- **VMs**: `lab` reads the VM's host key through Proxmox each time and accepts only that one.
  If it cannot, commands stop, except `lab ssh`, which warns and uses SSH's normal check.
- **Machines**: you confirm the fingerprint when you add one. `lab` accepts only that key.

SSH logins with a password are off in images.

## What `lab rm` takes back

`lab rm` deletes the VM and its disks, with the copies of logins and secrets on them. It also:

- removes the VM's SSH key from your GitHub account, if `lab` added it
- takes back the newest Codex login, if the VM is running
- forgets which secrets the VM was given

It does not:

- make copied tokens invalid. The GitHub and Claude tokens are shared by all your VMs and
  go on working.
- delete backups of the VM, or anything a program there has sent elsewhere.

VMs deleted on Proxmox's web page skip all of this, and their SSH key stays on GitHub.
Look for keys named `lab/...` in your GitHub settings.

`lab machine rm` removes the logins, secrets and shell setup from the machine, and its SSH
key from GitHub if `lab` added it. It does not take a key back that
`lab machine authorize` put on nodes, but names the nodes. See [machines](machines.md#remove).

## If a VM is compromised

1. Stop it: `lab stop web --force`.
2. At each provider, revoke or change every login and secret it had. `lab secrets ls` and
   `lab keys ls` show which. `lab rm`, `lab keys rm` and `lab secrets revoke` only delete
   copies.
3. Remove its SSH key from GitHub. `lab rm web` does that too.
4. Sign in again with `lab keys add`, and provision your other VMs.

Turning off a login with `lab init` removes nothing from VMs that already have it.
