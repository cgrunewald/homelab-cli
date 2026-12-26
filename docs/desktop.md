# Desktop

```bash
lab new dev-1 --desktop      # a new VM with a desktop
lab desktop setup dev-1      # or add one to a VM you have
lab desktop dev-1            # open it; Ctrl-C disconnects
```

This installs XFCE, Google Chrome and TigerVNC on the VM. It is made
for Ubuntu VMs, such as those from a `lab` image, and does not work on
[machines](machines.md).

The desktop starts with the VM and keeps running when you disconnect. Programs started
over SSH open on it, so you can watch an agent use a browser.

On macOS, `lab desktop` opens Screen Sharing. On Linux, it opens your viewer for `vnc://`
links. If there is none, it prints the link to open in a VNC viewer yourself.

VNC has no network port, not even inside the VM. It listens on a socket file that only
your user can open, reached through SSH. While you are connected, a port on your
computer's own `127.0.0.1` leads to it. Each `lab desktop` sets a new random password.
