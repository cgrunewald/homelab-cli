# Networking

`lab` needs SSH from your computer to the nodes and to the VMs. It uses IPv4 for VMs.
New VMs join the node's `bridge`, on `vlan` if you set one, and get an address by DHCP.
If that network is not yours, your computer needs a route to it.

## How nodes are found

A node is found by its bare name, or by the address in `~/.ssh/config`. Where the bare
name means nothing, such as on another network with a VPN home, `lab` tries the name
with your `domain`, such as `pve1.lan`, and then the address where the node last
answered. It still checks the node's host key.

## Names of VMs

VMs are reached by the address that Proxmox reports, so `lab` works without DNS. Names
are for you and your browser: `http://web.lan:3000`.

Many home routers put the names of DHCP clients in their DNS, under a domain such as
`lan`. If yours does, set it:

```bash
lab init --domain lan --yes
```

A new VM asks for an address before it knows its own name, so the router can know it by
the name of the image. Provisioning checks this and asks again if needed. If the router
still does not know the name, `lab` says so and gives you the address. That is not an
error. If your router never learns names, use `--domain none`, which skips the check.

`lab ls --ips` shows the addresses.

## Services on VMs

A service must listen on `0.0.0.0`, not `127.0.0.1`, for you to open it from another
device. Everyone on that network can then open it too. Docker's `-p 3000:3000` does the
same. Use `-p 127.0.0.1:5432:5432` for what should stay inside the VM.

Provisioning turns on lingering, so a systemd user service keeps running after you log
out. If you use Claude or Codex, the [skill](provisioning.md#the-skill) tells them all of
this. It gives them the DNS name of a VM, or its address if there is no name. A machine
on a Tailscale network uses its name there, and any other the address `lab` has for it.

## Away from home

`lab` works over any VPN that reaches your home network. It has no setting for it.

### Example: Tailscale on a GL.iNet router

These steps were written for a GL.iNet Flint 2. Other routers differ. The example uses
the home network `192.0.2.0/24`, the router `192.0.2.1` and the domain `lan`. Put in
your own.

1. On the router: Applications > Tailscale. Turn it on, sign in, and turn on
   "Advertise LAN Subnets" ("Allow Remote Access LAN" before firmware 4.9).
2. In the Tailscale admin console, on the router's machine page, approve the route
   `192.0.2.0/24`.
3. On the console's DNS page, add a custom nameserver `192.0.2.1` restricted to the
   domain `lan`.
4. Also disable key expiry on the router's machine page, or it drops off the tailnet
   after six months.
5. Turning on Tailscale makes the router name devices `<name>.<tailnet>.ts.net` instead
   of `<name>.lan`, and its DNS ignores the tailnet. To fix both, run this on the router
   (`ssh root@192.0.2.1`):

   ```sh
   echo 'domain=lan,192.0.2.0/24' >> /etc/dnsmasq.conf
   uci set dhcp.@dnsmasq[0].localservice='0'; uci commit dhcp
   /etc/init.d/dnsmasq restart
   ```

Linux devices away from home also need `sudo tailscale set --accept-routes`.
