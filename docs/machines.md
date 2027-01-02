# Linux machines

`lab` also works with Linux computers that are not Proxmox VMs, such as a desktop or a
NAS. It calls them machines. You can use it with machines only, and no Proxmox at all.

```bash
lab machine add nas me@192.0.2.20    # or, if ssh knows the name: lab machine add nas
lab provision nas                    # tools and logins
lab ssh nas
```

## Add

If your SSH key is not on the machine yet, `lab machine add` asks for your password there
and adds the key. If the machine takes no passwords, add the key to its
`~/.ssh/authorized_keys` yourself first. Its SSH server needs an ed25519 host key.

`lab machine add` takes the user, address and port from `~/.ssh/config` where you leave
them out, and asks for the user if that does not name one. `--port` sets the port.

It asks you to confirm the machine's SSH fingerprint once, unless your computer already
trusts it. In a script, use `--fingerprint`. After that `lab` accepts no other key. If
you reinstall the machine, `lab ls` shows `key changed`: remove it and add it again.

## What works

These work on both VMs and machines: `lab ls`, `lab load`, `lab info`, `lab ssh`,
`lab run`, `lab cp`, `lab provision`, `lab upgrade`, `lab secrets`, `lab agent`,
`lab tag` and `lab note`. Commands that change a VM itself, such as `lab rm`,
`lab resize`, `lab stop` and `lab desktop`, refuse machines.

`lab run --all` and `lab upgrade --all` include machines you have provisioned.

The list, with tags and notes, is in `~/.config/lab/machines.json` on your computer.

## Provision

`lab provision nas` is careful, because other things run there. It works in your home
directory and never uses `sudo`. If a package is missing, it prints the command to run.

It keeps the machine's own SSH key, git identity, and `gh`, Claude and Codex logins, and
adds only what is missing. As on VMs, [logins](provisioning.md#logins) are copied only if
you turned them on. With `github` on, the machine's SSH key is added to your GitHub
account.

It adds a line to `~/.bashrc`, and to `~/.zshrc` if you use zsh, that loads
`~/.config/lab/shell.sh`. For fish it writes `~/.config/fish/conf.d/lab.fish`. These put
`~/.local/bin` on the `PATH`, and make `claude` and `codex` go through `sr` if those
logins are on.

## Secrets

`lab secrets grant nas API_KEY` works as [on a VM](provisioning.md#other-secrets), but the
values are in memory under `/run/user/<uid>/lab-secrets`. `lab` does not restart machines,
so after a reboot run:

```bash
lab secrets push nas
```

This needs "lingering", or the secrets would vanish when you log out. `lab` turns it on
if the machine allows it, and otherwise prints the command to run there.

## Let it log in to the nodes

```bash
lab machine authorize nas                # every Proxmox node
lab machine authorize nas --node pve1    # only this one
```

This puts the machine's own key, `~/.ssh/id_ed25519.pub`, on the nodes, and then tries the
login from the machine. It prints the `ssh` command to use there, or why it does not work.
**Whoever uses that account on the machine is then root on the nodes**, so it asks first;
`--yes` skips that. It is safe to run again.

The machine must reach the nodes over the network itself. `lab` does not change its
`~/.ssh/config` or `known_hosts`, so `ssh` asks about each node's host key the first time.

To undo it, delete the line that ends in `me@nas` from `/root/.ssh/authorized_keys` on each
node. `lab machine rm` does not do that, but names the nodes.

## Copy

When a copy involves a machine and the two sides cannot connect, `lab cp` sends the data
through your computer.

## Remove

```bash
lab machine rm nas
```

This takes back the logins, secrets, shell setup and skill that `lab` added, and the SSH
key it added to GitHub. Your files and the installed tools stay. If the machine is
offline, it says what is left on it.
