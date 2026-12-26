# Security

## Reporting a problem

Please report security problems privately, not in a public issue:

1. Open the [Security tab](https://github.com/cgrunewald/homelab-cli/security) of this repository.
2. Choose "Report a vulnerability".

Only you and the maintainers can see the report. Say what an attacker could do, how to
reproduce it, and the output of `lab --version`. Remove tokens, keys, host names and
addresses from anything you paste.

This is a small project maintained in spare time, so there is no guaranteed response
time. Please allow time for a fix before you publish the details.

## Supported versions

Fixes go into the newest release only.

## What matters most

`lab` runs commands as root on Proxmox nodes and can copy logins and secrets to VMs. Of
most interest are problems that let:

- a VM or machine run commands on a node, on your computer or on another VM
- a secret or login reach a VM it was not given to, or show up in process arguments,
  logs or VM images
- a connection be accepted from a host with the wrong SSH key
- a VM name, tag, note or other data from a node or VM run as a command

Programs running on a VM as your user can read the logins and secrets that VM was
given. That is by design and not a vulnerability.
