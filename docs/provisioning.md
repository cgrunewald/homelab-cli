# Provisioning

`lab new` provisions each VM it makes, unless you add `--no-provision`. You can do it
yourself at any time, and it is safe to run again:

```bash
lab provision web
```

If a step fails, `lab` warns, goes on with the others, and says at the end what is
incomplete. Fix the warnings and run it again.

## What every VM gets

With no logins turned on, provisioning:

- makes an SSH key on the VM
- copies your git name and email from this computer
- puts your user in the `docker` group
- turns on "lingering", so your user's services run without a login
- asks the VM's network for its [DNS name](networking.md)
- tags the VM `lab-managed`

The tools themselves, such as git, Docker and Node.js, come with the
[image](images-and-nodes.md).

[Linux machines](machines.md) are treated more carefully.

## Logins

Logins are off until you turn them on. Each is separate:

| Name | What happens on each VM you provision |
|---|---|
| `github` | adds the VM's SSH key to your GitHub account, and signs in `gh` with a token |
| `claude` | installs Claude Code and `sr`, and copies all Claude tokens you saved |
| `codex` | installs Codex and `sr`, and copies a Codex login |

**Programs on the VM can use these logins as you.** Read [security](security.md) first.

`sr` is a separate tool, [github.com/cgrunewald/sr](https://github.com/cgrunewald/sr),
that runs Claude Code and Codex across accounts. It is installed only for those two.

### Turn them on

On your computer, install `gh` for GitHub, `claude` for Claude and `codex` for Codex.
Name every login you want, since the list replaces the old one:

```bash
gh auth refresh -h github.com -s admin:public_key  # for github: lets lab add SSH keys
lab init --provision github,claude,codex --yes
lab keys setup                                     # one browser approval per login
lab provision web                                  # for VMs that exist already
```

`lab keys setup` offers only the logins that are on. For Claude it goes through the
accounts `sr` knows on this computer. `sr` tracks names, not tokens, so each account
needs its own token for VMs. Without `sr` here, or if it knows no accounts, it offers
one named `main`. Run it again after you add an account.

If you turn a login off later, VMs that have it keep it. To take a login from a VM,
delete the VM, or change the login at the provider.

### Where they are kept

| Login | On your computer | On the VM | On `lab rm` |
|---|---|---|---|
| `git` over SSH | nowhere | an SSH key made on the VM | removed from GitHub |
| `gh` | the [secret store](configuration.md#where-secrets-are-kept): one token shared by every VM, separate from your own `gh` login | `~/.config/gh/hosts.yml` | deleted with the VM |
| Claude | the secret store: a one-year subscription token per account, shared by every VM | the `sr` account's directory | deleted with the VM |
| Codex | `~/.config/lab/keys/codex/` | `~/.codex/auth.json` | newest copy kept on your computer |

### Manage them

```bash
lab keys                     # list them, and who uses each
lab keys add github
lab keys add claude work
lab keys add codex
lab keys rm claude work      # forget it here; VMs that have it keep it
```

`lab keys add github` also reads a token from stdin, such as a fine-grained one with
less access:

```bash
lab keys add github < token.txt
```

### Codex logins

VMs share one Codex login by default. Codex renews it about every 8 days, and the VM
that renews first can sign the others out. `lab provision web` fixes that: it sends the
newest copy among the VMs that share it. If Codex refuses that one too, sign in again
under the name that `lab keys` shows, then provision:

```bash
lab keys add codex vm-1
lab provision web
```

OpenAI advises one login per machine. To give a VM its own, which nothing else can sign
out:

```bash
lab provision web --codex own
lab provision web --codex shared     # back again
```

`lab new` takes `--codex` too, and `"share_codex": false` in the
[configuration](configuration.md) makes separate logins the default.

Delete VMs with `lab rm` while they are running, so that `lab` gets the newest copy.

## Claude and Codex on a VM

`claude` and `codex` run through `sr`, in a shell or as `lab ssh web -- claude`.
`command claude` bypasses `sr`. For sessions that go on without you, see
[agents](agents.md).

```bash
lab upgrade web              # update sr, Claude Code and Codex
lab upgrade --all            # on every running VM and machine tagged lab-managed
```

To install `sr` from a checkout instead of its latest release, add
`--sr-from ~/src/sr` to `lab new`, `lab provision` or `lab upgrade`. This needs Go on
your computer.

### The skill

If either agent is on, `lab` gives it a skill named `lab-environment`. It tells the
agent where it is running, how to run a service that outlives its session, which
address to give you, and how to use secrets. It is in `~/.claude/skills` and
`~/.codex/skills`. Provision again to update it. A skill of that name that `lab` did
not write is left alone.

## Other secrets

For API keys and the like. Only the VMs you choose get them:

```bash
lab secrets set OPENAI_API_KEY           # hidden prompt
lab secrets set DEPLOY_KEY < key.pem     # or from a file
lab secrets grant web OPENAI_API_KEY
lab ssh web -- lab-run OPENAI_API_KEY -- npm test
```

A secret is at most 2048 bytes. Values are kept in your computer's
[secret store](configuration.md#where-secrets-are-kept). A VM holds them in memory under
`/run/lab-secrets`, outside disk snapshots. Only commands started with `lab-run` get
them in their environment, but any program running there as you can read the files.

`lab start` and `lab reboot` send them again. After any other restart, or after you
change a value, send them yourself:

```bash
lab secrets push web
```

To take them back:

```bash
lab secrets revoke web OPENAI_API_KEY
lab secrets rm OPENAI_API_KEY            # after it is revoked everywhere
```

Prefer narrow, expiring credentials made for one VM, and keep production keys off VMs.
