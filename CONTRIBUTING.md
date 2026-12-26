# Contributing

Bug reports and small, focused pull requests are welcome. For a new command or a
change in behavior, please open an issue first.

## The code

- `lab` is the whole program: one file, Python 3.9 or newer, standard library only.
  Please keep it that way. There is nothing to build or install.
- `test_lab.py` holds the tests.

## Tests

```bash
python3 -m unittest -q test_lab
```

They take a few seconds and need no Proxmox node, network or login. CI runs them
on Linux and macOS with the oldest and newest supported Python.

Tests never use SSH. `FakeRunner` stands in for it: it gives canned answers to the
commands `lab` sends, and records them in `calls` (on nodes), `scripts` (scripts on
nodes) and `vm_calls` (on VMs). A test makes a `Lab` with some made-up VMs, runs a
command, and checks what was sent or printed:

```python
class StopTest(Base):
    def test_stop(self):
        l = self.make([vm(100, "web")])
        self.call(l, "stop", "web")
        self.assertIn(("pve1", ["qm", "shutdown", "100", "--timeout", "120"]), l.runner.calls)
```

Add a test that fails without your change. If your change sends a new command, teach
`FakeRunner` the answer a real node gives.

## Trying a change without a node

Run any command against the fake runner. `LAB_CONFIG` points at an empty directory,
so your own configuration is not used:

```bash
LAB_CONFIG=$(mktemp -d)/config.json LAB_NODES=pve1 python3 -c '
import test_lab as t
t.lab.main(["ls"], runner=t.FakeRunner([t.vm(100, "web", tags="dev")]))'
```

This covers commands that talk to nodes. `lab keys`, `lab secrets` and provisioning
also use logins stored on your computer, so try those through tests, where `Base`
replaces them.

If you do test on a real node, use a VM you can lose, and say in the pull request
what you ran.

## Style

- Match the code around you: short functions, plain names, comments only for the why.
- Messages to the user are plain sentences that say what to do next. Raise `LabError`
  for anything the user can fix.
- Never put a secret in process arguments or output. Send it on stdin.
- Ask before anything destructive, and make commands safe to run again.
- In examples and tests use nodes `pve1` and `pve2`, user `me`, and addresses from
  `192.0.2.0/24`. Leave out real names, hosts and keys.
- Add a line under "Unreleased" in `CHANGELOG.md` for changes that users will notice.

Report security problems as described in [SECURITY.md](SECURITY.md), not in an issue.
By contributing you agree that your work is under the [MIT license](LICENSE).
