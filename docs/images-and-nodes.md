# Images and nodes

## Build an image

```bash
lab image build                       # on default_node, else the first node
lab image build --node pve2 --storage tank --disk 100G
lab image ls
```

An image is a Proxmox template that `lab new` clones. Build one on every node that
should get VMs. Build again now and then to refresh its packages: `lab new` uses the
newest image on the node, and falls back to the template with VMID `default_template`.
VMs that exist do not change.

Old images stay until you delete them with `lab rm`. Proxmox refuses that while linked
clones of the image exist.

The build runs as root on the node and takes several minutes. It:

1. installs `libguestfs-tools` on the node, if it is missing
2. downloads the Ubuntu 24.04 cloud image and checks it against its published checksums
3. updates its packages, and adds those in `image_packages` and Node.js
4. turns off SSH logins with a password
5. makes the template, with your public SSH keys, your user and DHCP

Images hold your public keys and never a login or secret.

The [settings](configuration.md) for images are `image_url`, `image_packages`,
`node_major`, `ssh_pubkeys`, `vm_user`, `vm_cores`, `vm_ram`, `vm_disk`, `bridge` and
`vlan`. They count when an image is built, so build a new one after you change them.
`image_url` must be an x86-64 Ubuntu cloud image, with a `SHA256SUMS` file next to it.

### Storage

Without `--storage`, `lab` picks an active storage that can hold VM disks: ZFS first,
then LVM-thin, which both make instant clones, then any other. If Proxmox says that a
storage cannot make linked clones, use `lab new web --full`.

### If `apt-get update` fails

A new Proxmox node uses the enterprise repositories, which refuse nodes without a
subscription. Switch to the no-subscription repository on the node's web page, or use
`lab bootstrap`, which does it for you but also upgrades every package.

## A new Proxmox node

Install Proxmox VE 9 with the node's final name and a fixed address, and leave the
disk for VMs blank. Then name all your nodes, old and new, and set this one up:

```bash
lab init --nodes pve1,pve2 --yes
lab bootstrap pve2 192.0.2.12
```

The first time, it shows the node's SSH fingerprint and asks for the root password
once, to add your key. If the name does not work yet, the address goes in
`~/.ssh/config`. Then it shows its plan and asks before it:

1. makes the ZFS pool `tank` on the blank disk and lets Proxmox use it
2. turns off the enterprise repositories and uses `pve-no-subscription`
3. **upgrades every package on the node**
4. builds the VM image as template 9000, the same one `lab image build` makes

`pool` and `default_template` change the name and number. If there is a new kernel, it
offers to reboot, but not while VMs or containers run on the node.

You can run it again: it does only what is missing, plus any upgrades. If the
connection drops during the upgrade, the upgrade continues, and its log is
`/var/log/lab-upgrade.log` on the node.

It never erases a disk. A disk with anything on it is refused, and with several blank
ones you choose with `--pool-disk`. If the node limits ZFS's cache nowhere yet, making
the pool also limits it to 10% of RAM, at most 16G, as the Proxmox installer does.

No blank disk? If `pool` names a storage that Proxmox already has, such as
`local-lvm`, step 1 is skipped.

## Turn everything off, or restart it

```bash
lab shutdown      # every VM and container, then every node
lab reboot        # the same, then starts again what was running
```

Both list the nodes and what runs on them, and go on only if you type `yes`. No option
answers for you, and without a terminal they refuse. Every configured node must answer first.

VMs and containers get 120 seconds to shut down. If one does not, every node stays on, and
`lab` names it. What did shut down stays off.

`lab reboot` waits up to 10 minutes for each node. It starts only what was running before,
and sends VMs their secrets again. After `lab shutdown`, turn the nodes on by hand, then use
`lab start` for each VM that Proxmox does not start itself.

Run them on a computer that is not one of these VMs: it would go off halfway. Linux
machines added with `lab machine add` are left alone.

## Placement and limits

Without `--node`, `lab new` picks the node with the largest share of RAM left, among
those that are online, have an image and have room. `default_node` wins ties.

`lab new`, `lab start`, `lab resize` and `lab reboot` refuse to go past these limits
unless you add `--force`. Only running VMs and containers count towards RAM and CPU.

| Limit | Default | Settings |
|---|---|---|
| RAM | the node's total, less 10G for Proxmox and ZFS | `reserve_ram`, `ram_ratio` |
| CPU | 4 cores promised per CPU thread | `cpu_ratio` |
| Disk really in use | warn at 80%, refuse at 90% | `disk_warn`, `disk_max` |

A node with 16G of RAM therefore has 6G for VMs, too little for one with the default
8G. Lower `vm_ram` or `reserve_ram` there.

`lab nodes` shows what is promised, what is really in use, and how many more VMs of the
default size fit. VMs started by Proxmox itself, at boot or from its web page, are not
checked.
