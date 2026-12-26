# lab

Lightweight, zero-dependency Python 3 CLI for managing Proxmox VMs across `pve1`, `pve2`, and `pve3`, and other Linux machines, over SSH.

## Design
- **Single source of truth:** Proxmox VM config itself — native `tags` for labels, native `description` for notes, live resources via `pvesh get /cluster/resources --type vm --output-format json`, and live IPv4 via `qemu-guest-agent`.
- **Standalone & clustered:** Queries reachable nodes in parallel, works with the nodes that answer, and deduplicates by `(node, vmid)` once nodes are clustered.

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

A node is found by its bare name, or the address in `~/.ssh/config`. Where the bare
name means nothing, such as on another network with a VPN home, `lab` tries
`<node>.lan` and then the address where the node last answered, and still checks
its host key. When a node that answered before stops answering, `lab ls` says so and
names the VMs it had. A node that never answered is only shown by `lab nodes` and
`lab -v`. `lab` remembers this in `~/.config/lab/nodes.json`.

## Commands
- `lab machine [ls | add <name> [user@host] | rm <name>]`: Linux machines that are not VMs
- `lab ls [--type vm|machine|template] [--tag T] [--node N] [--all] [--ips] [--json]`
- `lab load [--type vm|machine] [--tag T] [--node N] [--json]`: the current CPU load, RAM and disk use of each
- `lab info <target> [--json]`
- `lab bootstrap <node> [address] [--pool-disk DISK] [--reboot]`: set up a freshly installed Proxmox node
- `lab image build [--node pve1] [--storage tank] [--disk 60G]` / `lab image ls`
- `lab new <name> [--node pve1] [--template 9000] [--cores 4] [--ram 8G] [--disk 60G] [--tags a,b] [--note "..."] [--no-provision] [--desktop]`
- `lab nodes [--json]`: how much room each node has
- `lab resize <target> [--cores 8] [--ram 16G] [--disk 120G] [--reboot]`: disks can only grow; cores and RAM need a reboot
- `lab provision <target>`: install tools and keys; safe to run again
- `lab upgrade <target> | --all`: update `sr` and every agent CLI
- `lab keys [setup | ls | add github | add claude|codex <name> | rm ...]`
- `lab secrets [ls | set <NAME> | rm <NAME> | grant <target> <NAME>... | revoke <target> <NAME>... | push <target>]`
- `lab ssh <target> [--user calvin] [-- cmd...]`
- `lab desktop <target>` / `lab desktop setup <target>`: open a VM's desktop on the Mac, or install one
- `lab agent [start | ls | events | send | wait | stop | rm]`: claude and codex sessions on a VM or machine
- `lab run <name>... | --all | --tag T -- cmd...`: run a command on VMs or nodes; several run at once
- `lab cp <src> <dst>`: a VM side is `name:path`. VM to VM goes directly, with a key that works once for one directory
- `lab completion [fish | zsh | bash] [--install]`: set up tab completion
- `lab tag <target> [+a | -b | a,b]`
- `lab note <target> ["text" | --clear]`
- `lab start|stop|reboot <target>`
- `lab snap <target> [ls | create <name> | rollback <name> | rm <name>]`
- `lab rm <target> [--force]`

`lab load` and `lab info` show `2.5 of 4` for CPU: the 1-minute load average, and
the cores. RAM and disk are what is in use, without the disk cache. Each VM is asked
through its guest agent, because Proxmox counts the cache as used RAM. `?` means the
VM is on but did not answer. A VM that is off shows only its size.

## Images and keys

One-time setup on the Mac:

```bash
gh auth refresh -h github.com -s admin:public_key  # lets lab add each VM's SSH key
lab keys setup                                     # one browser approval per login
lab image build --node pve1                        # once per node; repeat to refresh packages
```

`lab keys setup` goes through the Claude accounts `sr` knows on the Mac. `sr`
tracks names, not tokens, so each account needs its own token for VMs. Run it
again after you add an account.

After that, `lab new api-1` clones the newest image on the node, installs
`sr`, Claude Code and Codex, and adds the keys. Images never contain keys.

| Key | Kept on the Mac | On the VM | On `lab rm` |
|---|---|---|---|
| `git` over SSH | nowhere | an SSH key made on the VM | removed from GitHub |
| `gh` | Keychain, a login shared by every VM with less access than the Mac's | `~/.config/gh/hosts.yml` | deleted with the VM |
| Claude | Keychain, one-year subscription token shared by every VM | the `sr` account's directory | deleted with the VM |
| Codex | `~/.config/lab/keys/codex/` | `~/.codex/auth.json` | newest copy kept on the Mac |

VMs share one Codex login, like Claude's. Codex renews it about every 8 days, and
the VM that renews first can sign the others out. `lab provision <vm>` fixes that:
it sends the newest copy among the VMs that share it. If Codex refuses that one
too, sign in again with `lab keys add codex <name>`, then provision.

`lab provision <vm> --codex own` (or `lab new`) gives a VM a login of its own, which
nothing else can sign out, and `--codex shared` goes back. `"share_codex": false` in
the config makes separate logins the default: OpenAI advises one per machine.
Delete VMs with `lab rm` while they are running, so that `lab` gets the newest copy.

On a VM, `claude` and `codex` run through `sr`, in a shell or as
`lab ssh api-1 -- claude`. Use `command claude` to bypass `sr`. `lab ssh`
checks each VM's host key through Proxmox, so reused IPs cause no warnings.

### Linux machines

```bash
lab machine add omarchy                    # or: lab machine add nas me@192.168.8.20
lab provision omarchy                      # tools and logins
lab ssh omarchy
```

A machine is its own type, next to VMs and templates. `ssh`, `run`, `cp`,
`provision`, `upgrade`, `secrets`, `tag`, `note`, `info` and `ls` work on both.
Commands that change a VM itself, such as `rm`, `resize` and `stop`, refuse
machines. `run --all` and `upgrade --all` include provisioned machines.

`add` asks you to confirm the machine's SSH fingerprint once; after that `lab`
accepts no other key. Your SSH key must already be on it (`ssh-copy-id`).

`provision` keeps the machine's own SSH key, git identity and `gh`, Claude and
Codex logins, and adds only what is missing. It works in your home directory
and never uses `sudo`; if a package is missing, it prints the command to run.
`claude` and `codex` go through `sr` in bash, zsh and fish.

`lab machine rm` takes back the logins and secrets `lab` added and leaves your
files and tools alone. If the machine is offline it says what is left on it.

Secrets live in memory under `/run/user`, so run `lab secrets push <name>` after
a reboot. This needs "lingering", which `lab` turns on if the machine allows it.

When a copy involves a machine and the two sides cannot connect, `lab cp` sends
it through the Mac. The machine list is in `~/.config/lab/machines.json`.

### Agents

```bash
lab agent start omarchy "fix the failing tests" --dir ~/code/app --worktree fix-tests \
    -- claude --dangerously-skip-permissions
lab agent events 3fa9c1d2 -f               # follow it live
lab agent send 3fa9c1d2 "now add a test"   # same conversation
lab agent wait 3fa9c1d2                    # block, then print only the answer
```

The command after `--` is `claude` (the default) or `codex`, with any options.
`lab` runs it as given and only adds what it needs to get events back. Nobody is
there to answer permission prompts, so without an option that allows a tool, the
agent is refused it.

`--worktree NAME` runs in a git worktree on a branch of that name, in
`<repo>.worktrees/NAME`. It is created if needed, from `--base` or the current
commit. `stop` and `rm` never delete a worktree. In `--dir`, `~` and
relative paths mean the home directory there.

Sessions run on the VM or machine and do not need this Mac. `events -f`
reconnects by itself and misses nothing. For scripts, `events --json` prints one
`{"n", "kind", "text"}` object per event, the same for both agents, `--since N`
skips what you have seen, and `--raw` prints the agent's own events. `start` prints
only the session ID on stdout, and reads the prompt from stdin if there is none.
`wait`, and anything with `-f`, exits 0 if the last turn worked and 1 if not.

Prompts and events are kept in `~/.local/state/lab/agents` there until `lab agent rm`.

### Services on VMs and machines

`lab provision` gives Claude and Codex a `lab-environment` skill. It tells them
where they are running, how to run a service that outlives their session, which
address to give you, and how to use secrets. Provision again to update it. It is
in `~/.claude/skills` and `~/.codex/skills`; a skill of that name that `lab` did
not write is left alone.

A VM is `http://<name>.lan:<port>`, from the router's DNS. `domain` in the config
changes `lan`. A machine on the tailnet uses its tailnet name, and any other the
address `lab` has for it.

To open VMs away from home, connect the router to the tailnet (GL.iNet Flint 2):

1. On the router: Applications > Tailscale. Turn it on, sign in, and turn on
   "Advertise LAN Subnets" ("Allow Remote Access LAN" before firmware 4.9).
2. In the Tailscale admin console, on the router's machine page, approve the
   route `192.168.8.0/24`.
3. On the console's DNS page, add a custom nameserver `192.168.8.1` restricted to
   the domain `lan`.
4. Also disable key expiry on the router's machine page, or it drops off the
   tailnet after six months.
5. Turning on Tailscale makes the router name devices `<name>.<tailnet>.ts.net`
   instead of `<name>.lan`, and its DNS ignores the tailnet. To fix both, run this
   on the router (`ssh root@192.168.8.1`):

   ```sh
   echo 'domain=lan,192.168.8.0/24' >> /etc/dnsmasq.conf
   uci set dhcp.@dnsmasq[0].localservice='0'; uci commit dhcp
   /etc/init.d/dnsmasq restart
   ```

Linux devices away from home also need `sudo tailscale set --accept-routes`.

### A new Proxmox node

Install Proxmox VE 9 with the node's final name (`pve2`) and a fixed address,
leaving the disk for VMs blank. Then:

```bash
lab bootstrap pve2 192.168.8.12
```

The first time, it shows the node's SSH fingerprint and asks for the root
password once, to add this Mac's key. If the name does not work yet, the address
goes in `~/.ssh/config`. It then shows its plan and asks before it:

1. makes the ZFS pool `tank` on the blank disk and lets Proxmox use it
2. turns off the enterprise repositories and uses `pve-no-subscription`
3. upgrades every package
4. builds the VM image as template 9000, the same one `lab image build` makes

If there is a new kernel, it offers to reboot. Running it again does only what is
missing, plus any upgrades. It never erases a disk: a disk with anything on it is
refused, and with several blank ones you choose with `--pool-disk`.

### Placement and limits

Without `--node`, `lab new` picks the node with the largest share of RAM left,
among those that are online, have an image and have room. Build an image on a
new node with `lab bootstrap` or `lab image build --node pve2` before it can be picked.

`lab new`, `start`, `resize` and `reboot` refuse to go past these limits unless
you add `--force`. Only running VMs and containers count towards RAM and CPU.

| Limit | Default | Setting in `~/.config/lab/config.json` |
|---|---|---|
| RAM | the node's total, less 10G for Proxmox and ZFS | `reserve_ram`, `ram_ratio` (1) |
| CPU | 4 cores promised per CPU thread | `cpu_ratio` |
| Disk really in use | warn at 80%, refuse at 90% | `disk_warn`, `disk_max` |

VMs started by Proxmox itself, at boot or from its web page, are not checked.

### Tab completion

```bash
lab completion fish --install           # fish
eval "$(lab completion zsh)"            # add to ~/.zshrc
eval "$(lab completion bash)"           # add to ~/.bashrc
```

Tab shows what fits next, with descriptions: commands, options, VMs (only
stopped ones for `lab start`), tags, snapshots, secret names, and files on a VM
for `lab cp api-1:`. Where there is nothing to pick, it lists the options.

VM names come from a list saved in `~/.cache/lab`, refreshed in the background,
so a VM made on another machine can take a second Tab to appear.

### Desktop

```bash
lab new dev-1 --desktop    # or, on an existing VM: lab desktop setup dev-1
lab desktop dev-1          # opens Screen Sharing; Ctrl-C disconnects
```

This installs XFCE, Chrome and TigerVNC. The desktop starts with the VM and
keeps running when you disconnect. Programs started over SSH open on it, so you
can watch an agent use a browser.

VNC has no network port, not even inside the VM: it listens on a socket file
only your user can open, reached through SSH. Each `lab desktop` sets a new
random password.

### Other secrets

```bash
lab secrets set OPENAI_API_KEY           # hidden prompt; or pipe a file in
lab secrets grant api-1 OPENAI_API_KEY   # only this VM gets it
lab ssh api-1 -- lab-run OPENAI_API_KEY -- npm test
```

Values stay in the Mac's Keychain. A granted VM holds them in memory under
`/run/lab-secrets`, outside disk snapshots, and only commands started with
`lab-run` get them in their environment. `lab start` and `lab reboot` send them
again; after any other restart use `lab secrets push <target>`.

Anything running on the VM as you, agents included, can still read what the VM
holds. Prefer narrow, expiring credentials made for one VM, and keep production
keys off VMs.

Use `--sr-from ~/projects/sr` to install `sr` from a checkout. Set
`ssh_pubkeys`, `image_packages`, `image_url` or `node_major` in
`~/.config/lab/config.json` to change what goes into an image.

## Tests
```bash
python3 -m unittest discover -v
```
