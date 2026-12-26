# Agents

This page is about agents that run on your VMs. For an agent on your own computer that should
use `lab` for you, see `lab --cli` in the [README](../README.md#commands).

`lab agent` runs Claude Code or Codex on a VM or machine, without you being connected.
First turn on the `claude` or `codex` [login](provisioning.md#logins) and provision the
VM or machine.

```bash
lab agent start web "fix the failing tests" --dir ~/code/app --worktree fix-tests \
    -- claude --permission-mode acceptEdits
lab agent ls
lab agent events 3fa9c1d2 -f               # follow it live
lab agent send 3fa9c1d2 "now add a test"   # same conversation
lab agent wait 3fa9c1d2                    # block, then print only the answer
lab agent stop 3fa9c1d2
lab agent rm 3fa9c1d2                      # delete its record
```

The start of a session ID is enough if only one session matches.

## The command

The command after `--` starts with `claude` or `codex`, with any options. Without one,
`lab` runs the agent whose login is on, or Claude if both are. It runs the command as
given and only adds what it needs to get events back.

Nobody is there to answer permission prompts, so without an option that allows a tool,
the agent is refused it. Options that allow everything, such as Claude's
`--dangerously-skip-permissions`, let the agent do whatever your user can do there,
including using the logins and secrets on it. Use them only on a VM you can lose.

Codex wants to run in a git repository. Outside one, add its option
`--skip-git-repo-check`.

## Where it runs

`--dir` is a directory on the VM. `~` and relative paths mean the home directory there,
which is also the default.

`--worktree NAME` runs in a git worktree on a branch of that name, in
`<repo>.worktrees/NAME`. It is created if needed, from `--base` or the current commit.
`lab agent stop` and `lab agent rm` never delete a worktree.

## Sessions

Sessions run on the VM or machine and do not need your computer. `events -f` reconnects
by itself and misses nothing. A reboot there ends a running turn, and
`lab agent send` continues the conversation.

Prompts and events are kept there in `~/.local/state/lab/agents` until `lab agent rm`.

## Scripts

- `lab agent start` prints only the session ID on stdout. Without a prompt, it reads one
  from stdin.
- `lab agent events 3fa9c1d2 --json` prints one `{"n", "kind", "text"}` object per
  event, the same for both agents. `--since 40` skips what you have seen, and `--raw`
  prints the agent's own events.
- `lab agent wait`, and anything with `-f`, exits with 0 if the last turn worked and 1 if
  not.
