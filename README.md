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
- `lab image build [--node pve1] [--storage tank] [--disk 60G]` / `lab image ls`
- `lab new <name> [--node pve1] [--template 9000] [--cores 4] [--ram 8G] [--disk 60G] [--tags a,b] [--note "..."] [--no-provision]`
- `lab provision <target>`: install tools and keys; safe to run again
- `lab upgrade <target> | --all`: update `sr` and every agent CLI
- `lab keys [setup | ls | add claude|codex <name> | rm claude|codex <name>]`
- `lab secrets [ls | set <NAME> | rm <NAME> | grant <target> <NAME>... | revoke <target> <NAME>... | push <target>]`
- `lab ssh <target> [--user calvin] [-- cmd...]`
- `lab tag <target> [+a | -b | a,b]`
- `lab note <target> ["text" | --clear]`
- `lab start|stop|reboot <target>`
- `lab snap <target> [ls | create <name> | rollback <name> | rm <name>]`
- `lab rm <target> [--force]`

## Images and keys

One-time setup on the Mac:

```bash
gh auth refresh -h github.com -s admin:public_key  # lets lab add each VM's SSH key
lab keys setup                                     # one browser approval per login
lab image build --node pve1                        # once per node; repeat to refresh packages
```

`lab keys setup` goes through the Claude accounts `sr` knows on the Mac. `sr`
tracks names, not tokens, so each account needs its own token for VMs. Run it
again when a VM needs another Codex login.

After that, `lab new api-1` clones the newest image on the node, installs
`sr`, Claude Code and Codex, and adds the keys. Images never contain keys.

| Key | Kept on the Mac | On the VM | On `lab rm` |
|---|---|---|---|
| GitHub | nowhere | an SSH key made on the VM | removed from GitHub |
| Claude | Keychain, one-year subscription token shared by every VM | the `sr` account's directory | deleted with the VM |
| Codex | `~/.config/lab/keys/codex/` | `~/.codex/auth.json` | taken back for the next VM |

Codex replaces its tokens as it runs, so a login is only lent to one VM at a
time. Delete VMs with `lab rm` while they are running, or the login has to be
added again.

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
