# Everyday use

A target is a VM's name, in any case, or its VMID. If two nodes have a VM with the
same name or VMID, add `--node pve1`.

## Look

```bash
lab ls                       # VMs and machines
lab ls --all --ips           # with templates and IP addresses
lab ls --tag dev --json      # for scripts
lab load                     # what each is using right now
lab info web                 # one VM, with its note and snapshots
lab nodes                    # how much room each node has
```

`lab load` and `lab info` show `2.5 of 4` for CPU: the 1-minute load average, and the
cores. RAM and disk are what is in use, without the disk cache. Each VM is asked
through its guest agent, because Proxmox counts the cache as used RAM. `?` means the
VM is on but did not answer. A VM that is off shows only its size. Containers (LXC)
are not listed.

If a node that answered before stops answering, `lab ls` says so and names the VMs it
had. A node that never answered is only shown by `lab nodes` and `lab -v ls`, unless
no node answers at all.

## Make, resize and delete

```bash
lab new web
lab new api-1 --node pve2 --cores 8 --ram 16G --disk 120G --tags dev,api --note "API tests"
lab resize api-1 --ram 24G --reboot
lab stop api-1
lab start api-1
lab rm api-1
```

`lab new` clones the newest [image](images-and-nodes.md) on the node, starts the VM and
[provisions](provisioning.md) it. `--no-provision` skips that last step and
`--no-start` leaves the VM off. The clone is linked to the image, which is fast and
takes little space. `--full` makes an independent copy.

Disks can only grow, and on a running VM the filesystem grows with the disk. New cores
and RAM need a reboot: `lab resize` asks, and `--reboot` answers yes.

`lab stop` shuts the VM down cleanly. `lab stop api-1 --force` cuts the power.
`lab reboot` without a name restarts [every node](images-and-nodes.md#turn-everything-off-or-restart-it).
`lab rm` asks first, then stops the VM hard and deletes its disks. See
[what it undoes](security.md#what-lab-rm-takes-back).

## Snapshots

```bash
lab snap web create before-upgrade --desc "still on version 1"
lab snap web
lab snap web rollback before-upgrade
lab snap web rm before-upgrade
```

A snapshot holds the disk, not the memory, so a VM is off after a rollback. Start it with
`lab start web`. The disk includes saved logins, so a rollback can bring back an old Codex
login. `lab provision web` replaces it.

## Tags and notes

```bash
lab tag web +prod -dev       # add and remove
lab tag web prod,api         # replace all
lab tag web --clear
lab note web "runs the blog"
lab note web --clear
```

These are Proxmox's own tags and notes, so its web page shows them too. `lab` uses two
tags itself: `lab-image` marks images and `lab-managed` marks what it has provisioned.

## Connect and run

```bash
lab ssh web
lab ssh web -- docker ps
lab ssh pve1                         # nodes work too, as root
lab run web api-1 -- uptime          # several at once
lab run --tag dev -- 'cd app && git pull'
lab run --all -- sudo apt-get update
```

`lab ssh` checks a VM's host key through Proxmox, so reused IP addresses cause no
warnings. `lab run --all` means every running VM and machine tagged `lab-managed`.
One quoted argument after `--` is a shell line. Several keep their own quoting.

## Copy

```bash
lab cp notes.txt web:
lab cp web:logs/ ./logs/
lab cp web:data.tar api-1:incoming/
```

A VM's side is `name:path`, from the home directory there. This uses `rsync`, which
must be on both sides. From VM to VM the data goes directly, with a key that works
once, for one directory, for ten minutes. `lab cp` does not copy to nodes.

## Tab completion

```bash
lab completion fish --install        # fish
eval "$(lab completion zsh)"         # add this line to ~/.zshrc
eval "$(lab completion bash)"        # add this line to ~/.bashrc
```

Tab shows what fits next, with descriptions: commands, options, VMs (only stopped
ones for `lab start`), tags, snapshots, secret names, and files on a VM for
`lab cp web:`. Where there is nothing to pick, it lists the options.

VM names come from a list saved in `~/.cache/lab` and refreshed in the background, so
a VM made on another computer can take a second Tab to appear.
