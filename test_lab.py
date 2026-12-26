import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader("lab", os.path.join(HERE, "lab"))
spec = importlib.util.spec_from_loader("lab", loader)
lab = importlib.util.module_from_spec(spec)
loader.exec_module(lab)

TOKEN = "sk-ant-oat01-abc"
GH_TOKEN = "gho_vmtoken"
AUTH = json.dumps({"tokens": {"refresh_token": "r1"}})
AUTH2 = json.dumps({"tokens": {"refresh_token": "r2"}})


class FakeRunner:
    def __init__(self, vms):
        self.vms, self.calls, self.scripts, self.vm_calls = vms, [], [], []
        self.auth = ""          # the VM's ~/.codex/auth.json
        self.uuid = "4793d38e-fb8c-41a3-bdef-cdea0160d949"
        self.fail = None        # substring of a VM command that should fail
        self.ram, self.disk, self.lxc = {"pve1": 60}, 5, []  # GB per node, percent used, containers
        self.usage = {}         # vmid -> what the usage script prints there

    def run(self, node, argv, timeout=60, connect_timeout=None):
        self.calls.append((node, [str(a) for a in argv]))
        s = " ".join(map(str, argv))
        if "cluster/resources" in s:
            return 0, json.dumps([v for v in self.vms if v["node"] == node]), ""
        if "/storage" in s:
            return 0, json.dumps([
                {"storage": "local", "type": "dir", "active": 1, "content": "iso"},
                {"storage": "local-lvm", "type": "lvmthin", "active": 1, "content": "images", "avail": 9},
                {"storage": "tank", "type": "zfspool", "active": 1, "content": "images", "avail": 5,
                 "used": self.disk, "total": 100}]), ""
        if s.startswith("pvesh get /nodes/") and "/lxc" in s:
            return 0, json.dumps(self.lxc), ""
        if "network-get-interfaces" in s:
            addr = lambda ip: [{"ip-address-type": "ipv4", "ip-address": ip}]
            return 0, json.dumps([{"name": "docker0", "ip-addresses": addr("172.17.0.1")},
                                  {"name": "eth0", "ip-addresses": addr("192.168.8.50")}]), ""
        if s.startswith("pvesh get /nodes/") and "/config" in s:
            return 0, json.dumps({"smbios1": "uuid=" + self.uuid, "cores": 4, "memory": "8192",
                                  "scsi0": "tank:vm-100-disk-0,discard=on,size=60G,ssd=1"}), ""
        if s.startswith("pvesh get /nodes/") and "/status" in s and node in self.ram:
            return 0, json.dumps({"cpuinfo": {"cpus": 32}, "loadavg": ["0.1"],
                                  "memory": {"total": self.ram[node] << 30, "used": 1 << 30}}), ""
        if "/proc/loadavg" in s:
            return 0, "".join("%d %s\n" % (i, json.dumps({"exitcode": 0, "out-data": self.usage[i]})
                                           if i in self.usage else "") for i in argv[5:]), ""
        if "ssh_host_ed25519" in s:
            return 0, json.dumps({"exitcode": 0, "out-data": "ssh-ed25519 HOSTKEY root@x\n"}), ""
        return 0, "", ""

    def target(self, node):
        return node

    def route(self, node):
        return []

    def address(self, node):
        return "192.168.8.11"

    def script(self, node, script, timeout=0):
        self.scripts.append((node, script))
        return 0

    def vm(self, ip, host_key, command, data=b"", **kw):
        self.vm_calls.append((ip, host_key, command, data.decode("utf-8", "replace")))
        if self.fail and self.fail in command:
            return 1, "", "boom"
        if command.startswith("cat ~/.ssh/id_ed25519.pub"):
            return 0, "ssh-ed25519 VMKEY host\n", ""
        if ".auth.new" in command:
            self.auth = data.decode()
        if command.startswith("cat ~/.codex/auth.json"):
            return 0, self.auth, ""
        return 0, "", ""


class FakeKeychain:
    def __init__(self):
        self.items, self.argv = {}, []

    def __call__(self, argv, input=None, **kw):
        self.argv.append(argv)
        if argv[1] == "-i":
            words = lab.shlex.split(input)
            self.items[words[words.index("-a") + 1]] = words[words.index("-w") + 1]
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        name = argv[argv.index("-a") + 1]
        found = name in self.items
        return types.SimpleNamespace(returncode=0 if found else 44, stdout=self.items.get(name, "") + "\n", stderr="")


def vm(vmid, name, node="pve1", template=0, status="running", tags=""):
    return {"vmid": vmid, "name": name, "node": node, "template": template, "status": status,
            "tags": tags, "type": "qemu", "maxmem": 8 << 30, "maxcpu": 4, "maxdisk": 60 << 30}


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name
        self.pub = os.path.join(d.name, "id.pub")
        with open(self.pub, "w") as f:
            f.write("ssh-ed25519 MAC me\n")
        self.gh_keys, self.gh_calls = [], []

    def make(self, vms):
        cfg = dict(lab.DEFAULTS, nodes=["pve1", "pve2"], ssh_pubkeys=[self.pub])
        l = lab.Lab(cfg, runner=FakeRunner(vms))
        self.chain = FakeKeychain()
        l.keys = lab.Keys(os.path.join(self.dir, "keys"), run=self.chain)
        l.gh = self.gh
        l.machines = lab.Machines(os.path.join(self.dir, "machines.json"))
        return l

    def gh(self, argv, data=None):
        self.gh_calls.append((argv, data))
        if argv == ["api", "meta"]:
            return json.dumps({"ssh_keys": ["ssh-ed25519 GITHUB"]})
        if "DELETE" in argv:
            self.gh_keys = [k for k in self.gh_keys if not argv[-1].endswith("/%d" % k["id"])]
            return ""
        if data:
            self.gh_keys.append(dict(json.loads(data), id=len(self.gh_calls)))
            return ""
        return json.dumps(self.gh_keys)

    def call(self, l, *argv):
        a = lab.build_parser().parse_args(argv)
        self.out, self.err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.err):
            return getattr(l, "cmd_" + a.command)(a) or 0


class ImageTest(Base):
    def test_build(self):
        l = self.make([vm(9000, "old", template=1), vm(9001, "x", node="pve2")])
        self.assertEqual(self.call(l, "image", "build"), 0)
        node, script = l.runner.scripts[0]
        self.assertEqual(node, "pve1")
        self.assertIn("VMID=9002\n", script)
        self.assertIn("STORAGE=tank\n", script)
        self.assertIn("ssh-ed25519 MAC", script)
        self.assertNotIn("sk-ant", script)
        p = lab.subprocess.run(["bash", "-n"], input=script, text=True)
        self.assertEqual(p.returncode, 0)

    def test_storage(self):
        lvm = {"storage": "local-lvm", "type": "lvmthin", "active": 1, "content": "images,rootdir"}
        self.assertEqual(lab.pick_storage([lvm]), "local-lvm")
        with self.assertRaises(lab.LabError):
            lab.pick_storage([lvm], "tank")

    def test_unreachable_node(self):
        l = self.make([])
        with self.assertRaises(lab.LabError):
            self.call(l, "image", "build", "--node", "pve9")

    def test_new_uses_newest_image_on_its_node(self):
        l = self.make([vm(9000, "ubuntu", template=1),
                       vm(9001, "lab-20260101-000000", template=1, tags="lab-image"),
                       vm(9002, "lab-20260201-000000", template=1, tags="lab-image"),
                       vm(9003, "lab-20260301-000000", node="pve2", template=1, tags="lab-image")])
        self.call(l, "new", "a", "--no-start")
        self.assertIn(("pve1", ["qm", "clone", "9002", "100", "--name", "a"]), l.runner.calls)

    def test_new_falls_back_to_default_template(self):
        l = self.make([vm(9000, "ubuntu", template=1)])
        self.call(l, "new", "a", "--no-start")
        self.assertIn(("pve1", ["qm", "clone", "9000", "100", "--name", "a"]), l.runner.calls)


class BootstrapTest(Base):
    KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"

    @staticmethod
    def disk(name, **kw):
        return dict({"name": name, "path": "/dev/" + name, "type": "disk", "size": 2 << 40, "model": "KINGSTON",
                     "serial": "S-" + name, "fstype": None, "pttype": None, "mountpoints": [None], "rm": False,
                     "ro": False, "tran": "nvme"}, **kw)

    def setUp(self):
        super().setUp()
        home = mock.patch.dict(os.environ, {"HOME": self.dir})
        home.start()
        self.addCleanup(home.stop)
        self.l = self.make([vm(9000, "tpl", template=1)])  # pve1 has one; pve2 has nothing
        self.config, self.known = os.path.join(self.dir, ".ssh/config"), os.path.join(self.dir, ".ssh/known_hosts")
        self.l.scan_host_key = lambda host, port: (self.KEY, [])
        self.l.ssh_settings = self.settings
        self.info = {"uid": "0", "hostname": "pve2", "pve": "9.3.1", "codename": "trixie", "pools": "",
                     "storages": "local\nlocal-lvm", "guests": "0"}
        self.disks = [self.disk("nvme0n1", pttype="gpt", children=[{"name": "nvme0n1p1"}]), self.disk("nvme1n1")]
        self.login, self.kernel = (0, "", ""), ""
        self.plain, self.l.runner.run = self.l.runner.run, self.remote

    def settings(self, address):
        host = "pve2"
        if os.path.exists(self.config):
            with open(self.config) as f:
                host = f.read().split("HostName ")[1].split()[0]
        return {"hostname": host, "user": "root", "port": "22"}

    def remote(self, node, argv, **kw):
        if argv == ["true"]:
            return self.login
        if isinstance(argv, str):
            info = dict(self.info, disks=json.dumps({"blockdevices": self.disks}))
            return 0, "\n".join(json.dumps(x) for x in info.items()), ""
        if lab.NODE_KERNEL in argv:
            return 0, self.kernel, ""
        return self.plain(node, argv, **kw)

    def boot(self, *more):
        return self.call(self.l, "bootstrap", "pve2", "192.168.8.12",
                         *(more or ("--yes", "--fingerprint", lab.fingerprint(self.KEY))))

    def scripts(self):
        return [next(n for n in ("POOL", "REPOS", "UPGRADE", "IMAGE")
                     if (lab.IMAGE_SCRIPT if n == "IMAGE" else getattr(lab, "NODE_" + n)) in s)
                for _, s in self.l.runner.scripts]

    def test_fresh_node(self):
        self.boot()
        self.assertEqual({n for n, _ in self.l.runner.scripts}, {"pve2"})
        self.assertEqual(self.scripts(), ["POOL", "REPOS", "UPGRADE", "IMAGE"])
        pool, image = self.l.runner.scripts[0][1], self.l.runner.scripts[3][1]
        self.assertIn("DISK=/dev/nvme1n1\nSERIAL=S-nvme1n1\n", pool)
        self.assertIn("VMID=9000\n", image)  # although pve1 uses that number too
        self.assertIn("/dev/nvme1n1: 2T KINGSTON", self.out.getvalue())
        with open(self.config) as f:
            self.assertIn("Host pve2\n  HostName 192.168.8.12\n  User root\n", f.read())
        with open(self.known) as f:
            self.assertEqual(f.read(), "192.168.8.12 %s\n" % self.KEY)
        self.assertEqual(os.stat(self.config).st_mode & 0o777, 0o600)

    def test_again_does_only_what_is_missing(self):
        self.info["storages"] += "\ntank"
        self.l.runner.vms.append(vm(9000, "lab-1", node="pve2", template=1, tags="lab-image"))
        self.boot()
        self.assertEqual(self.scripts(), ["REPOS", "UPGRADE"])

    def test_existing_pool_needs_no_disk(self):
        self.info["pools"], self.disks = "tank", []
        self.boot()
        self.assertIn("DISK=''\n", self.l.runner.scripts[0][1])

    def test_refuses_before_changing_anything(self):
        for change, why in (({"hostname": "pve1"}, "calls itself pve1"), ({"pve": ""}, "does not run Proxmox"),
                            ({"pve": "8.4.1"}, "9 or newer"), ({"uid": "1000"}, "as root")):
            with mock.patch.dict(self.info, change), self.assertRaisesRegex(lab.LabError, why):
                self.boot()
        self.disks.pop()
        with self.assertRaisesRegex(lab.LabError, "no blank disk(.|\n)*nvme0n1.*not blank"):
            self.boot()
        self.l.runner.vms.append(vm(9000, "web", node="pve2"))
        with self.assertRaisesRegex(lab.LabError, "not a template"):
            self.boot()
        with self.assertRaisesRegex(lab.LabError, "not one of the configured nodes"):
            self.call(self.l, "bootstrap", "pve9")
        self.assertEqual(self.l.runner.scripts, [])

    def test_asks_first(self):
        with mock.patch("sys.stdin", io.StringIO("")), self.assertRaisesRegex(lab.LabError, "nothing was changed"):
            self.boot("--fingerprint", lab.fingerprint(self.KEY))
        with mock.patch("sys.stdin", mock.Mock(isatty=lambda: True)), mock.patch("builtins.input", return_value="n"):
            self.boot("--fingerprint", lab.fingerprint(self.KEY))
        self.assertEqual(self.l.runner.scripts, [])

    def test_host_key(self):
        with self.assertRaisesRegex(lab.LabError, "not SHA256:no"):
            self.boot("--yes", "--fingerprint", "SHA256:no")
        with mock.patch("sys.stdin", io.StringIO("y\n")), self.assertRaisesRegex(lab.LabError, "not confirmed"):
            self.boot("--yes")
        self.l.scan_host_key = lambda host, port: (self.KEY, ["ssh-ed25519 OTHER"])
        with self.assertRaisesRegex(lab.LabError, "different host key"):
            self.boot()
        self.l.scan_host_key = lambda host, port: (None, [])
        with mock.patch.object(lab.time, "sleep") as sleep, self.assertRaisesRegex(lab.LabError, "no SSH server"):
            self.boot()
        self.assertEqual(sleep.call_count, 3)
        self.assertFalse(os.path.exists(self.known) or os.path.exists(self.config))

    def test_first_login_types_the_password_into_ssh_copy_id(self):
        self.login = (255, "", "root@pve2: Permission denied (publickey,password).")
        with mock.patch("sys.stdin", io.StringIO("")), self.assertRaisesRegex(lab.LabError, "ssh-copy-id -f -i"):
            self.boot()
        ran = []

        def copy(argv, **kw):
            ran.append((argv, kw))
            self.login = (0, "", "")
        with mock.patch("sys.stdin", mock.Mock(isatty=lambda: True)), mock.patch.object(lab.subprocess, "run", copy):
            self.boot()
        self.assertEqual(ran, [(["ssh-copy-id", "-f", "-i", self.pub, "pve2"], {})])  # its input is the terminal
        self.assertEqual(len(self.l.runner.scripts), 4)

    def test_repository_check_sees_repositories_not_downloaded_yet(self):
        self.assertIn("indextargets --no-release-info", lab.NODE_REPOS)

    def test_failed_step_stops(self):
        self.l.runner.script = lambda node, script, timeout=0: self.l.runner.scripts.append((node, script)) or 1
        with self.assertRaisesRegex(lab.LabError, "ZFS pool failed"):
            self.boot()
        self.assertEqual(self.scripts(), ["POOL"])

    def test_pool_disk(self):
        used, blank = self.disks
        usb, zvol = self.disk("sda", tran="usb"), self.disk("zd0")
        self.assertIs(lab.pool_disk([used, blank, usb, zvol]), blank)
        for kw in ({"fstype": "zfs_member"}, {"pttype": "gpt"}, {"children": [{}]}, {"mountpoints": ["/x"]}):
            with self.subTest(kw), self.assertRaisesRegex(lab.LabError, "not blank"):
                lab.pool_disk([dict(blank, **kw)], "nvme1n1")
        other = self.disk("nvme2n1")
        with self.assertRaisesRegex(lab.LabError, "more than one"):
            lab.pool_disk([blank, other])
        for name in ("nvme2n1", "/dev/nvme2n1", "S-nvme2n1"):
            self.assertIs(lab.pool_disk([blank, other], name), other)
        with self.assertRaisesRegex(lab.LabError, "no disk 'sdz'"):
            lab.pool_disk([blank], "sdz")

    def test_new_kernel(self):
        self.kernel, self.info["guests"] = "7.1-pve\n", "2"
        self.boot("--yes", "--reboot", "--fingerprint", lab.fingerprint(self.KEY))
        self.assertNotIn(("pve2", ["systemctl", "reboot"]), self.l.runner.calls)
        self.info["guests"] = "0"
        ids = iter(["old", "new"])
        plain = self.l.runner.run
        self.l.runner.run = lambda n, argv, **kw: ((0, next(ids), "") if "/proc/sys/kernel/random/boot_id" in argv
                                                   else plain(n, argv, **kw))
        with mock.patch.object(lab.time, "sleep"):
            self.boot("--yes", "--reboot", "--fingerprint", lab.fingerprint(self.KEY))
        self.assertIn(("pve2", ["systemctl", "reboot"]), self.l.runner.calls)


class KeysTest(Base):
    def test_claude_token_stays_out_of_arguments_and_files(self):
        l = self.make([])
        l.keys.add_claude("work", TOKEN)
        self.assertEqual(l.keys.claude_token("work"), TOKEN)
        self.assertNotIn(TOKEN, str(self.chain.argv))
        with open(l.keys.index) as f:
            self.assertNotIn(TOKEN, f.read())

    def test_rejects_api_keys(self):
        l = self.make([])
        for bad in ("sk-ant-api03-x", "", 'sk-ant-oat01-"x'):
            with self.assertRaises(lab.LabError):
                l.keys.add_claude("work", bad)
        with self.assertRaises(lab.LabError):
            l.keys.add_codex("one", '{"OPENAI_API_KEY":"x"}')

    def test_codex_login_goes_to_one_vm_at_a_time(self):
        k = self.make([]).keys
        k.add_codex("one", AUTH)
        self.assertEqual(os.stat(k.codex_path("one")).st_mode & 0o777, 0o600)
        self.assertEqual(k.lend_codex("pve1/100"), ("one", AUTH))
        self.assertIsNone(k.lend_codex("pve1/101"))
        with self.assertRaises(lab.LabError):
            k.remove("codex", "one")
        k.return_codex("one", AUTH2)
        self.assertEqual(k.lend_codex("pve1/101"), ("one", AUTH2))
        k.return_codex("one", None)
        self.assertIsNone(k.lend_codex("pve1/102"))


class KeysSetupTest(Base):
    def test_uses_sr_accounts(self):
        l = self.make([])
        l.keys.add_claude("work", TOKEN)
        l.sr_accounts = lambda p: {"claude": ["default", "home", "work"], "codex": ["default"]}[p]
        added = []
        l.add_claude = added.append
        l.add_github = lambda: added.append("github")
        l.add_codex = lambda name=None: added.append("codex")
        answers = iter(["y", "", "n", "y"])
        with mock.patch("builtins.input", lambda q: next(answers)):
            self.call(l, "keys", "setup")
        self.assertEqual(added, ["github", "main", "codex"])


class SecretsTest(Base):
    def sent(self, l):
        return {c.rsplit("/", 1)[1]: d for _, _, c, d in l.runner.vm_calls if "/.new &&" in c}

    def test_only_granted_vms_get_secrets(self):
        l = self.make([vm(100, "a")])
        for n in ("ONE", "TWO"):
            l.keys.set_secret(n, b"s3cret $x\"\n" + n.encode())
        self.call(l, "secrets", "grant", "a", "ONE")
        self.assertEqual(self.sent(l), {"ONE": 's3cret $x"\nONE'})
        for _, _, command, data in l.runner.vm_calls:
            self.assertNotIn("s3cret", command)
        with open(l.keys.index) as f:
            self.assertNotIn("s3cret", f.read())
        self.assertNotIn("s3cret", str(self.chain.argv) + str(l.runner.calls) + self.out.getvalue())
        with self.assertRaises(lab.LabError):
            self.call(l, "secrets", "grant", "a", "NOPE")
        with self.assertRaises(lab.LabError):
            self.call(l, "secrets", "rm", "ONE")

    def test_reused_vmid_gets_nothing(self):
        l = self.make([vm(100, "a")])
        l.keys.set_secret("ONE", b"v")
        self.call(l, "secrets", "grant", "a", "ONE")
        l.runner.vm_calls.clear()
        l.runner.uuid = "00000000-0000-0000-0000-000000000000"
        self.call(l, "provision", "a")
        self.assertEqual(self.sent(l), {})

    def test_revoke_and_rm_end_the_grant(self):
        for argv in (("secrets", "revoke", "a", "ONE"), ("rm", "a", "--force")):
            l = self.make([vm(100, "a")])
            l.keys.set_secret("ONE", b"v")
            self.call(l, "secrets", "grant", "a", "ONE")
            self.call(l, *argv)
            self.assertEqual(l.keys.granted(l.runner.uuid), [])

    def test_start_sends_secrets_again(self):
        l = self.make([vm(100, "a", status="stopped")])
        l.keys.set_secret("ONE", b"v")
        self.call(l, "secrets", "grant", "a", "ONE")
        self.assertEqual(self.sent(l), {})
        self.call(l, "start", "a")
        self.assertEqual(self.sent(l), {"ONE": "v"})

    def test_values(self):
        k = self.make([]).keys
        for bad in (b"", b"a\0b", b"x" * 3000):
            with self.assertRaises(lab.LabError):
                k.set_secret("ONE", bad)
        k.set_secret("ONE", b"\xff\n\n")
        self.assertEqual(k.secret("ONE"), b"\xff\n\n")
        for shell in ("sh", "bash"):
            for s in (lab.LAB_RUN, lab.SECRETS_PREPARE):
                self.assertEqual(lab.subprocess.run([shell, "-n"], input=s, text=True).returncode, 0)


class SSHTest(Base):
    def argv(self, l, *cmd):
        a = lab.build_parser().parse_args(["ssh", "a"])
        a.cmd = list(cmd)
        with mock.patch("os.execvp") as ex, contextlib.redirect_stderr(io.StringIO()):
            l.cmd_ssh(a)
        return ex.call_args[0][1]

    def test_checks_the_key_from_proxmox(self):
        argv = self.argv(self.make([vm(100, "a")]))
        self.assertIn("KnownHostsCommand=/bin/echo lab-vm ssh-ed25519 HOSTKEY", argv)
        self.assertIn("StrictHostKeyChecking=yes", argv)
        self.assertEqual(argv[-1], "calvin@192.168.8.50")

    def test_command_uses_the_shell_setup(self):
        argv = self.argv(self.make([vm(100, "a")]), "claude", "-p", "hi")
        self.assertEqual(argv[-2], "calvin@192.168.8.50")
        self.assertTrue(argv[-1].endswith("; claude -p hi"))
        self.assertIn("shell.sh", argv[-1])

    def test_falls_back_without_a_key(self):
        l = self.make([vm(100, "a")])
        l.host_key = mock.Mock(side_effect=lab.LabError("no"))
        self.assertEqual(self.argv(l), ["ssh", "calvin@192.168.8.50"])

    def test_shell_functions(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(d + "/.local/bin")
            with open(d + "/.local/bin/sr", "w") as f:
                f.write('#!/bin/sh\necho "sr:$*"\n')
            os.chmod(d + "/.local/bin/sr", 0o755)
            for shell in ("sh", "bash"):
                p = lab.subprocess.run([shell, "-c", lab.SHELL_SETUP + "claude -p 'a b'\ncodex x"], text=True,
                                       env={"HOME": d, "PATH": "/usr/bin:/bin"}, stdout=lab.subprocess.PIPE)
                self.assertEqual(p.stdout, "sr:claude -p a b\nsr:codex x\n")


class DesktopTest(Base):
    def open(self, answer, *argv):
        l = self.make([vm(100, "a")])
        real = l.runner.vm
        l.runner.vm = lambda *a, **kw: (0, answer, "") if real(*a, **kw)[0] == 0 else None
        tunnel = mock.Mock(**{"poll.return_value": None, "wait.side_effect": [KeyboardInterrupt, 0]})
        with mock.patch.object(lab.subprocess, "Popen", return_value=tunnel) as popen, \
                mock.patch.object(lab.subprocess, "run", return_value=mock.Mock(returncode=0)) as run, \
                mock.patch.object(lab.socket, "socket") as sock, mock.patch.object(lab.sys, "platform", "darwin"):
            s = sock.return_value.__enter__.return_value
            s.getsockname.return_value, s.connect_ex.return_value = ("127.0.0.1", 5999), 0
            self.assertEqual(self.call(l, "desktop", *argv), 0)
        return l, popen.call_args[0][0], run.call_args[0][0], tunnel

    def test_open(self):
        l, ssh, viewer, tunnel = self.open("/run/user/1000/lab-vnc.sock\n", "a")
        self.assertIn("127.0.0.1:5999:/run/user/1000/lab-vnc.sock", ssh)
        self.assertIn("StrictHostKeyChecking=yes", ssh)
        _, _, command, password = l.runner.vm_calls[0]
        self.assertEqual(viewer, ["open", "vnc://:%s@127.0.0.1:5999" % password.strip()])
        self.assertNotIn(password.strip(), command + str(ssh))
        tunnel.terminate.assert_called_once()

    def test_bad_answers(self):
        for answer, message in (("missing", "lab desktop setup a"), ("/etc/x -oFoo", "unexpected")):
            with self.assertRaisesRegex(lab.LabError, message):
                self.open(answer, "a")

    def test_setup(self):
        l = self.make([vm(100, "a")])
        self.assertEqual(self.call(l, "desktop", "setup", "a"), 0)
        self.assertIn("xfce4", l.runner.vm_calls[-1][3])
        for bad in (["setup"], ["a", "b"], ["setup", "a", "b"]):
            with self.assertRaisesRegex(lab.LabError, "usage"):
                self.call(l, "desktop", *bad)

    def test_new_needs_a_running_provisioned_vm(self):
        for opt in ("--no-start", "--no-provision"):
            l = self.make([vm(9000, "t", template=1)])
            with self.assertRaises(lab.LabError):
                self.call(l, "new", "b", "--desktop", opt)
            self.assertEqual(l.runner.calls, [])

    def test_scripts_parse(self):
        for s in (lab.DESKTOP_SETUP, lab.DESKTOP_OPEN, lab.DESKTOP_SESSION):
            self.assertEqual(lab.subprocess.run(["bash", "-n"], input=s, text=True).returncode, 0)


class CompletionTest(Base):
    def setUp(self):
        super().setUp()
        self.l = self.make([vm(100, "api", tags="web;db"), vm(101, "off", status="stopped", tags="db"),
                            vm(9000, "tpl", template=1)])

    def tab(self, line):
        """Values offered at the end of the line."""
        *words, cur = line.split(" ")
        self.c = lab.Completer(self.l)
        return [v for v, _ in self.c.complete(words, cur)]

    def test_every_option_is_explained_and_completes(self):
        sub = next(x for x in lab.build_parser()._actions if isinstance(x, lab.argparse._SubParsersAction))
        self.assertEqual(set(sub.choices), {x.dest for x in sub._choices_actions if x.help})
        for cmd, sp in sub.choices.items():
            for act in sp._actions:
                with self.subTest(cmd=cmd, arg=act.dest):
                    if act.option_strings:
                        self.assertTrue(act.help)
                    if act.nargs != 0 and not act.choices and act.dest not in lab.FREE_TEXT:
                        self.assertTrue(hasattr(lab.Completer, "%s_%s" % (cmd, act.dest))
                                        or hasattr(lab.Completer, "any_" + act.dest))
                    if act.choices:
                        help_ = {"provider": lab.PROVIDER_HELP, "type": lab.TYPE_HELP, "codex": lab.CODEX_HELP}.get(
                            act.dest) or lab.ACTION_HELP[cmd]
                        self.assertLessEqual(set(act.choices), set(help_))

    def test_commands_and_options(self):
        self.assertIn("ssh", self.tab(""))
        self.assertIn("--nodes", self.tab("-"))
        self.assertEqual(self.tab("nonsense "), [])
        self.assertIn("--cores", self.tab("new "))
        self.assertNotIn("--cores", self.tab("new x --cores 4 "))
        self.assertIn("--tag", self.tab("ls --tag db "))
        self.assertEqual(self.tab("new node"), [])
        self.assertEqual(self.tab("--nodes pve1,"), ["pve1,pve2"])
        self.assertEqual(self.tab("ls --node=p"), ["--node=pve1", "--node=pve2"])

    def test_vms_that_fit(self):
        self.assertEqual(self.tab("info "), ["api", "off", "tpl"])
        self.assertEqual(self.tab("rm "), ["api", "off"])
        self.assertEqual(self.tab("start "), ["off"])
        self.assertEqual(self.tab("stop "), ["api"])
        self.assertEqual(self.tab("info 1"), ["100", "101", "9000"])
        self.assertEqual(self.tab("rm --node pve2 "), ["--force"])
        self.assertEqual(self.tab("ssh "), ["api", "pve1", "pve2"])
        self.assertEqual(self.tab("run api "), ["--", "pve1", "pve2"])
        self.assertEqual(self.tab("run --all "), ["--"])
        self.assertIn("claude", self.tab("ssh api -- "))
        self.assertEqual(self.tab("ssh api -- git "), [])
        self.assertEqual(self.tab("desktop "), ["setup", "api"])
        self.assertEqual(self.tab("desktop setup "), ["api"])

    def test_tags(self):
        self.assertEqual(self.tab("ls --tag "), ["db", "web"])
        self.assertEqual(self.tab("new x --tags db,"), ["db,web"])
        self.assertEqual(self.tab("tag off "), ["+web", "-db"])
        self.assertEqual(self.tab("tag off +"), ["+web"])
        self.assertEqual(self.tab("tag api -")[:3], ["-db", "-web", "--node"])

    def test_keys_and_secrets(self):
        self.l.keys.save({"claude": ["main"], "codex": {"vm-1": None}, "secrets": {"A": {"u": "api"}, "B": {}}})
        self.l.sr_accounts = lambda provider: ["default", "work"]
        self.assertEqual(self.tab("keys rm codex "), ["vm-1"])
        self.assertEqual(self.tab("keys add claude "), ["main", "work"])
        self.assertEqual(self.tab("secrets rm "), ["A", "B"])
        self.assertEqual(self.tab("secrets grant "), ["api", "off"])
        self.assertEqual(self.tab("secrets grant api "), ["B"])
        self.assertEqual(self.tab("secrets revoke api "), ["A"])
        self.assertEqual(self.chain.argv, [])  # never opens the Keychain

    def test_copy(self):
        self.assertEqual(self.tab("cp "), ["api:"])
        self.assertTrue(self.c.files)
        self.assertEqual(self.tab("cp ./a"), [])
        self.assertTrue(self.c.files)
        self.l.runner.vm = lambda *a, **kw: (0, ".env\na b.txt\nsrc/\n", "")
        self.assertEqual(self.tab("cp x api:work/"), ["api:work/a b.txt", "api:work/src/"])
        self.assertIn("api:work/.env", self.tab("cp x api:work/."))
        self.assertFalse(self.c.files)

    def test_copy_remembers_where_the_vm_is(self):
        self.l.cache = os.path.join(self.dir, "vms.json")
        self.tab("cp x api:")
        with mock.patch.object(self.l, "locate", return_value=("192.168.8.51", "NEW")) as locate:
            self.tab("cp x api:")
            locate.assert_not_called()
            self.assertEqual(self.l.runner.vm_calls[-1][:2], ("192.168.8.50", "ssh-ed25519 HOSTKEY"))
            answers = [(255, "", "host key mismatch"), (0, "new.txt\n", "")]
            self.l.runner.vm = lambda *a, **kw: answers.pop(0)
            self.assertEqual(self.tab("cp x api:"), ["api:new.txt"])
            locate.assert_called_once()

    def test_errors_stay_quiet(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(lab, "load_config", side_effect=lab.LabError("bad")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(lab.main(["__complete", "fish", "info", ""]), 1)
        self.assertEqual(out.getvalue() + err.getvalue(), "")

    def test_saved_list(self):
        self.l.cache = os.path.join(self.dir, "cache", "vms.json")
        self.tab("info ")
        asked = len(self.l.runner.calls)
        self.l._inv = None
        with mock.patch.object(lab.subprocess, "Popen") as popen:
            self.assertEqual(self.tab("info "), ["api", "off", "tpl"])
            popen.assert_not_called()
            os.utime(self.l.cache, (1, 1))
            self.tab("info ")
            self.tab("info ")
            popen.assert_called_once()  # in the background
        self.assertEqual(len(self.l.runner.calls), asked)
        self.l.cfg["nodes"] = ["pve1"]
        self.tab("info ")
        self.assertGreater(len(self.l.runner.calls), asked)

    def test_scripts(self):
        for shell in ("bash", "zsh"):
            if shutil.which(shell):
                self.assertEqual(lab.subprocess.run([shell, "-n"], input=lab.COMPLETION_SCRIPTS[shell],
                                                    text=True).returncode, 0)
        with mock.patch.dict(os.environ, XDG_DATA_HOME=self.dir):
            self.call(self.l, "completion", "fish", "--install")
        with open(os.path.join(self.dir, "fish/vendor_completions.d/lab.fish")) as f:
            self.assertEqual(f.read(), lab.COMPLETION_SCRIPTS["fish"])


class ResizeTest(Base):
    def qm(self, l):
        return [c for _, c in l.runner.calls if c[0] == "qm" and c[1] in ("set", "disk", "reboot")]

    def test_resize_and_reboot(self):
        l = self.make([vm(100, "a")])
        self.assertEqual(self.call(l, "resize", "a", "--cores", "8", "--ram", "16G", "--disk", "120G", "--reboot"), 0)
        self.assertEqual(self.qm(l), [["qm", "set", "100", "--cores", "8", "--memory", "16384"],
                                      ["qm", "disk", "resize", "100", "scsi0", "122880M"],
                                      ["qm", "reboot", "100"]])
        self.assertIn("cores 4 -> 8, RAM 8G -> 16G, disk 60G -> 120G", self.out.getvalue())

    def test_never_reboots_unasked(self):
        l = self.make([vm(100, "a")])
        with mock.patch("sys.stdin", io.StringIO()):
            self.call(l, "resize", "a", "--cores", "8")
        self.assertEqual(self.qm(l), [["qm", "set", "100", "--cores", "8"]])
        self.assertIn("lab reboot a", self.out.getvalue())

    def test_bad_sizes_change_nothing(self):
        for bad in (["--disk", "30G"], ["--cores", "33"], ["--cores", "0"], ["--ram", "64G"], ["--ram", "8"], []):
            l = self.make([vm(100, "a")])
            with self.assertRaises(lab.LabError):
                self.call(l, "resize", "a", *(["--cores", "8"] + bad if "--cores" not in bad and bad else bad))
            self.assertEqual(self.qm(l), [])

    def test_same_size_is_a_no_op(self):
        l = self.make([vm(100, "a")])
        self.call(l, "resize", "a", "--cores", "4", "--ram", "8G", "--disk", "60G", "--reboot")
        self.assertEqual(self.qm(l), [])

    def test_must_fit_on_the_node(self):
        for args, vms in ((["--ram", "16G"], [dict(vm(101, "b"), maxmem=40 << 30)]),
                          (["--cores", "8"], [dict(vm(101, "b"), maxcpu=124)])):
            l = self.make([vm(100, "a")] + vms)
            with self.assertRaisesRegex(lab.LabError, "does not have room"):
                self.call(l, "resize", "a", *args)
            self.assertEqual(self.qm(l), [])
            self.call(l, "resize", "a", "--reboot", "--force", *args)
            self.assertIn("warning", self.err.getvalue())
            self.assertEqual(len(self.qm(l)), 2)

    def test_shrinking_is_allowed_on_a_full_node(self):
        l = self.make([vm(100, "a"), dict(vm(101, "b"), maxmem=55 << 30)])
        self.call(l, "resize", "a", "--ram", "4G", "--reboot")
        self.assertEqual(self.qm(l)[0], ["qm", "set", "100", "--memory", "4096"])

    def test_reboot_checks_a_waiting_resize(self):
        l = self.make([dict(vm(100, "a"), maxmem=4 << 30), dict(vm(101, "b"), maxmem=45 << 30)])
        with self.assertRaisesRegex(lab.LabError, "RAM: needs 8G, but 45G of 50G"):
            self.call(l, "reboot", "a")
        self.assertEqual(self.qm(l), [])
        l = self.make([vm(100, "a"), dict(vm(101, "b"), maxmem=55 << 30)])
        self.call(l, "reboot", "a")  # nothing is waiting


class InventoryTest(Base):
    def test_trusts_the_nodes_own_list(self):
        l = self.make([vm(100, "gone"), vm(101, "a", status="stopped", tags="x"), vm(102, "b", "pve2")])
        run = l.runner.run
        own = [{"vmid": 101, "name": "a", "status": "running", "cpus": 8, "maxmem": 1 << 30},
               {"vmid": 103, "name": "fresh", "status": "stopped", "tags": "y"}]
        l.runner.run = lambda node, argv, **kw: (
            (0, json.dumps(own), "") if argv[2] == "/nodes/pve1/qemu" else run(node, argv, **kw))
        got = {v["name"]: v for v in l.all_vms()}
        self.assertEqual(sorted(got), ["a", "b", "fresh"])  # pve2 gave no list of its own
        self.assertEqual((got["a"]["status"], got["a"]["maxcpu"], got["a"]["tags"]), ("running", 8, ""))
        self.assertEqual((got["fresh"]["node"], got["fresh"]["type"]), ("pve1", "qemu"))


class LostNodeTest(Base):
    def lab(self, down=(), memory="nodes.json"):
        l = self.make([vm(100, "a"), vm(101, "Ddd"), vm(102, "b", "pve2"), vm(9000, "tpl", template=1)])
        run = l.runner.run
        l.runner.run = lambda node, argv, **kw: (
            (255, "", "ssh: Could not resolve hostname " + node) if node in down else run(node, argv, **kw))
        l.remember_nodes(os.path.join(self.dir, memory))
        return l

    def test_a_node_that_stops_answering_is_reported_with_its_vms(self):
        self.assertEqual(self.call(self.lab(), "ls"), 0)
        self.assertEqual(self.err.getvalue(), "")
        l = self.lab(down=["pve1"])
        self.assertEqual(self.call(l, "ls", "--json"), 0)
        self.assertEqual([v["name"] for v in json.loads(self.out.getvalue())], ["b"])
        self.assertIn("pve1 does not answer, so its VMs are missing here (last seen: Ddd, a)", self.err.getvalue())
        with self.assertRaisesRegex(lab.LabError, "ddd was last seen on pve1, which does not answer"):
            l.find("ddd")
        with self.assertRaisesRegex(lab.LabError, "no VM with name 'other'"):
            l.find("other")
        with self.assertRaisesRegex(lab.LabError, "pve1 has a VM named 'ddd', and does not answer"):
            self.call(l, "new", "ddd")
        # still remembered the next time, and well again once it answers
        self.call(self.lab(down=["pve1"]), "ls")
        self.assertIn("last seen: Ddd, a", self.err.getvalue())
        self.call(self.lab(), "ls")
        self.assertEqual(self.err.getvalue(), "")

    def test_a_node_that_never_answered_is_not_news(self):
        self.call(self.lab(down=["pve2"]), "ls")
        self.assertEqual(self.err.getvalue(), "")

    def test_a_login_on_a_silent_node_is_not_called_gone(self):
        l = self.lab(down=["pve1"])
        l.keys.codex_text, l.keys.keep_codex = lambda n: AUTH, lambda n, t: None
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            l.newest_codex("vm-1", ["pve1/100", "pve2/999"])
        self.assertIn("pve1/100: its node does not answer", err.getvalue())
        self.assertIn("pve2/999: it no longer exists", err.getvalue())

    def test_a_damaged_memory_is_ignored(self):
        for text in ("{", "[]", '{"pve1": 3}'):
            with open(os.path.join(self.dir, "bad.json"), "w") as f:
                f.write(text)
            self.assertEqual(lab.NodeMemory(f.name).nodes, {})


class UsageTest(Base):
    USAGE = "load=2.49\nram_used_kb=1572864\ndisk_used_kb=12582912\n"

    def setUp(self):
        super().setUp()
        self.l = self.make([vm(100, "busy"), vm(101, "mute"), vm(102, "off", status="stopped"), vm(900, "tpl", template=1)])
        self.l.runner.usage[100] = self.USAGE

    def test_ls_shows_sizes_and_does_not_ask_for_usage(self):
        self.call(self.l, "ls", "--all")
        self.assertRegex(self.out.getvalue(), r"STATUS +CPU +RAM +DISK +TAGS")
        self.assertRegex(self.out.getvalue(), r"busy .*running +4 +8G +60G")
        self.call(self.l, "ls", "--json")
        self.assertFalse({"load", "memory_used_bytes", "disk_used_bytes"} & set(json.loads(self.out.getvalue())[0]))
        self.assertFalse([c for _, c in self.l.runner.calls if "/proc/loadavg" in " ".join(c)])

    def test_load(self):
        self.assertEqual(self.call(self.l, "load"), 0)
        self.assertRegex(self.out.getvalue(), r"STATUS +CPU LOAD +RAM +DISK")
        lines = {x.split()[1]: x for x in self.out.getvalue().splitlines()}
        self.assertRegex(lines["busy"], r"2\.5 of 4 +1\.5G of 8G +12G of 60G")
        self.assertRegex(lines["mute"], r"\? of 4 +\? of 8G +\? of 60G")  # unknown is not idle
        self.assertRegex(lines["off"], r"stopped +4 +8G +60G")
        self.assertNotIn("tpl", lines)
        asked = [c[5:] for _, c in self.l.runner.calls if "/proc/loadavg" in " ".join(c)]
        self.assertEqual(asked, [["100", "101"]])  # one connection for the whole node

    def test_load_filters(self):
        self.l = self.make([vm(100, "a", tags="x"), vm(101, "b"), vm(200, "c", node="pve2", tags="x")])
        self.call(self.l, "load", "--tag", "x", "--node", "pve1")
        self.assertEqual([x.split()[1] for x in self.out.getvalue().splitlines()[1:] if x.split()[0].isdigit()], ["a"])
        asked = [c[5:] for _, c in self.l.runner.calls if "/proc/loadavg" in " ".join(c)]
        self.assertEqual(asked, [["100"]])

    def test_load_json(self):
        self.call(self.l, "load", "--json")
        got = {d["name"]: (d["load"], d["memory_used_bytes"], d["disk_used_bytes"]) for d in json.loads(self.out.getvalue())}
        self.assertEqual(got, {"busy": (2.49, 1536 << 20, 12 << 30), "mute": (None,) * 3, "off": (None,) * 3})

    def test_info(self):
        self.call(self.l, "info", "busy")
        self.assertRegex(self.out.getvalue(), r"CPU load: +2\.5 of 4\nRAM: +1\.5G of 8G\nDisk: +12G of 60G")

    def test_bad_answers_are_unknown(self):
        self.assertEqual(lab.parse_usage("load=\nram_used_kb=x\nnoise\n"),
                         {"load": None, "ram_used": None, "disk_used": None})

    def test_script_runs_in_plain_sh(self):
        for script in (lab.USAGE_PROBE, lab.USAGE_ASK):
            self.assertEqual(lab.subprocess.run(["sh", "-n"], input=script, text=True).returncode, 0)


class RouteTest(unittest.TestCase):
    def route(self, names, config="hostname pve1\n", last=None):
        r = lab.Runner({"vm_user": "me", "domain": "lan"})
        r.last_address = {"pve1": last} if last else {}
        with mock.patch.object(lab, "lookup", names.get), mock.patch.object(
                lab.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout=config)):
            return r.route("pve1"), r.address("pve1"), r.ssh_argv("pve1", "x")

    def test_bare_name_or_ssh_config_is_left_alone(self):
        self.assertEqual(self.route({"pve1": "10.0.0.1"})[:2], ([], "10.0.0.1"))
        self.assertEqual(self.route({"pve1.lan": "10.0.0.1"}, "hostname 10.0.0.9\n")[0], [])
        self.assertEqual(self.route({"pve1.lan": "10.0.0.1"}, "hostname pve1\nproxyjump gate\n")[0], [])

    def test_then_the_domain_then_the_last_address(self):
        want = lambda ip: ["-o", "HostName=" + ip, "-o", "HostKeyAlias=pve1"]
        route, address, argv = self.route({"pve1.lan": "10.0.0.1"}, last="10.0.0.2")
        self.assertEqual((route, address), (want("10.0.0.1"), "10.0.0.1"))
        self.assertEqual(argv[-2:], ["pve1", "x"])
        self.assertIn("HostName=10.0.0.1", argv)
        self.assertEqual(self.route({}, last="10.0.0.2")[0], want("10.0.0.2"))
        self.assertEqual(self.route({})[:2], ([], None))


class MachineTest(Base):
    KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
    PROBE = "system=Linux\narch=x86_64\nos=Arch Linux\ncpus=16\nram_kb=33554432\ndisk_kb=1048576\nuptime=60\n"

    def setUp(self):
        super().setUp()
        self.l = self.make([vm(100, "api")])
        self.l.scan_host_key = lambda host, port: (self.KEY, [])
        self.l.ssh_settings = lambda address: {"hostname": "10.0.0.5", "user": "me", "port": "22"}
        self.replies = {"system=$(uname": self.PROBE, "missing=": "missing=\n", "sr status": "[]"}
        self.sent = []
        self.l.runner.vm = self.remote

    def remote(self, ip, key, command, data=b"", **kw):
        self.sent.append((ip, key, command, data.decode(), kw))
        for part, reply in self.replies.items():
            if part in command + data.decode():
                return reply if isinstance(reply, tuple) else (0, reply, "")
        return 0, "ssh-ed25519 BOXKEY x\n" if "id_ed25519.pub" in command else "", ""

    def add(self, name="box"):
        self.call(self.l, "machine", "add", name, "me@box.lan", "--fingerprint", lab.fingerprint(self.KEY))
        return self.l.machines.get(name)

    def test_add(self):
        m = self.add()
        self.assertEqual((m["type"], m["user"], m["address"], m["port"]), ("machine", "me", "box.lan", 22))
        self.assertEqual(os.stat(self.l.machines.path).st_mode & 0o777, 0o600)
        ip, key, _, _, kw = self.sent[0]
        self.assertEqual((ip, key, kw["user"], kw["port"]), ("box.lan", self.KEY, "me", 22))

    def test_add_refuses(self):
        fp = lab.fingerprint(self.KEY)
        for argv, why in ((["pve1"], "Proxmox node"), (["api"], "a VM named"), (["7"], "invalid"),
                          (["x", "--fingerprint", "SHA256:no"], "not SHA256:no")):
            with self.assertRaisesRegex(lab.LabError, why):
                self.call(self.l, "machine", "add", *argv)
        with mock.patch("sys.stdin", io.StringIO("y\n")), self.assertRaisesRegex(lab.LabError, "not confirmed"):
            self.call(self.l, "machine", "add", "x")
        self.l.scan_host_key = lambda host, port: (self.KEY, ["ssh-ed25519 OTHER"])
        with self.assertRaisesRegex(lab.LabError, "different host key"):
            self.call(self.l, "machine", "add", "x", "--fingerprint", fp)
        self.l.scan_host_key = lambda host, port: (self.KEY, [self.KEY])  # this Mac trusts it already
        for reply, why in (((255, "", "me@box: Permission denied (publickey)."), "ssh-copy-id"),
                           ("system=Darwin\n", "Darwin")):
            self.replies["system=$(uname"] = reply
            with self.assertRaisesRegex(lab.LabError, why):
                self.call(self.l, "machine", "add", "x")
        self.assertEqual(self.l.machines.all(), [])
        self.replies["system=$(uname"] = self.PROBE
        self.call(self.l, "machine", "add", "x")
        with self.assertRaisesRegex(lab.LabError, "same machine as x"):
            self.call(self.l, "machine", "add", "y")

    def test_vm_commands_refuse_machines(self):
        self.add()
        for argv in (["rm", "box", "--force"], ["start", "box"], ["stop", "box"], ["reboot", "box"], ["snap", "box"],
                     ["resize", "box", "--cores", "2"], ["desktop", "box"], ["desktop", "setup", "box"]):
            with self.assertRaisesRegex(lab.LabError, "box is a machine"):
                self.call(self.l, *argv)
        with self.assertRaisesRegex(lab.LabError, "a machine named"):
            self.call(self.l, "new", "box")
        self.assertFalse([c for _, c in self.l.runner.calls if c[0] == "qm"])

    def test_ls_and_info(self):
        self.add()
        self.call(self.l, "ls", "--json")
        self.assertEqual([(d["name"], d["type"], d["status"]) for d in json.loads(self.out.getvalue())],
                         [("api", "vm", "running"), ("box", "machine", "online")])
        self.call(self.l, "ls", "--type", "vm")
        self.assertNotIn("box", self.out.getvalue())
        self.replies["system=$(uname"] = (255, "", "Host key verification failed.")
        self.l.runner.calls.clear()
        self.call(self.l, "machine")
        self.assertIn("key changed", self.out.getvalue())
        self.call(self.l, "info", "box")
        self.assertIn("SHA256:", self.out.getvalue())
        self.assertEqual(self.l.runner.calls, [])  # works while Proxmox is down

    def test_usage(self):
        self.add()
        self.replies["system=$(uname"] = self.PROBE + UsageTest.USAGE
        self.call(self.l, "load", "--type", "machine")
        self.assertRegex(self.out.getvalue(), r"online +2\.5 of 16 +1\.5G of 32G +12G of 1G")
        self.call(self.l, "ls", "--type", "machine")
        self.assertRegex(self.out.getvalue(), r"online +16 +32G +1G")
        self.call(self.l, "info", "box", "--json")
        self.assertIn('"load": 2.49', self.out.getvalue())
        self.replies["system=$(uname"] = (255, "", "timed out")
        self.call(self.l, "load", "--type", "machine")
        self.assertRegex(self.out.getvalue(), r"offline +- +- +-")

    def test_tag_and_note(self):
        self.add()
        self.call(self.l, "tag", "box", "+gpu")
        self.call(self.l, "note", "box", "in", "the", "closet")
        self.call(self.l, "note", "box")
        self.assertEqual(self.out.getvalue(), "in the closet\n")
        self.assertEqual([v["name"] for v in self.l.running_with("gpu")], ["box"])

    def test_provision_and_remove(self):
        self.l.keys.add_claude("main", TOKEN)
        self.l.keys.add_claude("theirs", TOKEN)
        self.l.keys.add_github("me", GH_TOKEN)
        self.l.keys.add_codex("vm-1", AUTH)
        self.replies["sr status"] = json.dumps([{"provider": "claude", "account": "theirs"}])
        m = self.add()
        self.assertEqual(self.call(self.l, "provision", "box"), 0)
        self.assertIn("keeping its own Claude login 'theirs'", self.err.getvalue())
        m = self.l.machines.get("box")
        self.assertEqual((m["added"], m["tags"]), (["gh", "claude/main"], "lab-managed"))
        self.assertEqual(self.l.keys.codex_lease("machine/" + m["id"]), "vm-1")
        self.assertEqual(self.gh_keys[0]["title"], "lab/machine/%s/box" % m["id"])
        for _, _, command, data, _ in self.sent:
            self.assertNotIn("sudo ", (command + data).replace("how=\"sudo ", "").replace("run once: sudo ", ""))
            self.assertNotIn(TOKEN, command)
        self.sent.clear()
        self.replies["cat ~/.codex/auth.json"] = AUTH2
        self.call(self.l, "machine", "rm", "box", "--force")
        commands = " ".join(c for _, _, c, _, _ in self.sent)
        self.assertIn("sr remove claude main", commands)
        self.assertNotIn("theirs", commands)
        self.assertIn("gh auth logout", commands)
        self.assertIn("rm -f ~/.codex/auth.json", commands)
        self.assertEqual((self.l.keys.load()["codex"], self.gh_keys, self.l.machines.all()), ({"vm-1": None}, [], []))

    def test_functions_and_aliases_are_not_installed_tools(self):
        check = lab.MACHINE_SETUP[lab.MACHINE_SETUP.index("have() {"):lab.MACHINE_SETUP.index("t=$(mktemp")]
        fake = os.path.join(self.dir, "shell")
        tool = os.path.join(self.dir, "tool")
        for says, want in (("claude", 1), ("alias claude=old", 1), ("/opt/x/claude", 0), ("", 1)):
            with open(fake, "w") as f:
                f.write("#!/bin/sh\necho welcome\necho '%s'\n" % says)
            os.chmod(fake, 0o755)
            p = lab.subprocess.run(["bash", "-c", "timeout() { shift; \"$@\"; }\nclaude() { :; }\n" + check + "have claude"],
                                   env={"PATH": "/usr/bin:/bin", "SHELL": fake})
            self.assertEqual(p.returncode, want, says)

    def test_keeps_its_own_gh_and_codex(self):
        self.l.keys.add_github("me", GH_TOKEN)
        self.l.keys.add_codex("vm-1", AUTH)
        self.replies.update({"missing=": "missing=\ngh_login=yes\n", "cat ~/.codex/auth.json": AUTH2})
        self.add()
        self.call(self.l, "provision", "box")
        self.assertEqual(self.l.machines.get("box")["added"], [])
        self.assertEqual(self.l.keys.load()["codex"], {"vm-1": None})

    def test_remove_while_offline(self):
        self.l.keys.add_codex("vm-1", AUTH)
        self.add()
        self.call(self.l, "provision", "box")
        self.replies["system=$(uname"] = (255, "", "timed out")
        self.call(self.l, "machine", "rm", "box", "--force")
        self.assertIn("still on box", self.err.getvalue())
        self.assertEqual(self.l.keys.load()["codex"], {"vm-1": "stale"})

    def test_undelivered_secret_is_not_granted(self):
        self.l.keys.set_secret("A", b"1")
        m = self.add()
        self.call(self.l, "secrets", "grant", "box", "A")
        self.assertIn("/run/user/$(id -u)/lab-secrets", self.sent[-1][2])
        self.assertEqual(self.l.keys.granted(m["id"]), ["A"])
        self.l.keys.revoke(m["id"])
        self.replies["lingers"] = (1, "", "secrets would vanish")
        with self.assertRaisesRegex(lab.LabError, "vanish"):
            self.call(self.l, "secrets", "grant", "box", "A")
        self.assertEqual(self.l.keys.granted(m["id"]), [])

    def test_quoting(self):
        text = "a'b \\ $HOME \\\\ \"x\"\n'"
        for shell in ("sh", "bash", "zsh", "fish"):
            if shutil.which(shell):
                p = lab.subprocess.run([shell, "-c", "printf %s " + lab.posix_quote(text)], capture_output=True, text=True)
                self.assertEqual(p.stdout, text, shell)
        self.assertEqual(lab.rsync_remote_path("my dir/*.txt", "openrsync: protocol version 29"), "my\\ dir/*.txt")
        self.assertEqual(lab.rsync_remote_path("my dir", "rsync  version 3.4.1  protocol version 32"), "my dir")

    def test_copy_goes_through_the_mac_if_needed(self):
        self.add()
        self.replies["mktemp -d ./"] = ""
        self.replies["case $DEST"] = "/home/me\n./\n"
        l, relayed = self.l, []
        l.relay = lambda *a: relayed.append(a[-1]) or 0
        self.replies["ssh-keyscan"] = (1, "", "")
        self.call(l, "cp", "api:x", "box:")
        self.assertEqual(relayed, ["api cannot reach box directly"])
        self.replies["ssh-keyscan"] = "10.0.0.5\n10.0.0.9\n"
        for rc, want in ((0, 1), (255, 2)):
            l.copy_direct = lambda *a, rc=rc: rc
            self.call(l, "cp", "api:x", "box:")
            self.assertEqual(len(relayed), want)
        l.copy_direct = lambda *a: 3  # no such file: no point in trying again
        with self.assertRaises(lab.LabError):
            self.call(l, "cp", "api:x", "box:")
        self.assertEqual(len(relayed), 2)

    def test_completion(self):
        self.add()
        tab = lambda *words: [v for v, _ in lab.Completer(self.l).complete(list(words[:-1]), words[-1])]
        self.assertEqual(tab("ssh", ""), ["api", "box", "pve1", "pve2"])
        self.assertEqual(tab("rm", ""), ["api"])
        self.assertEqual(tab("machine", "rm", ""), ["box"])
        self.assertEqual(tab("cp", ""), ["api:", "box:"])
        self.assertEqual(tab("ls", "--type", ""), ["vm", "machine", "template"])


class AgentTest(Base):
    def setUp(self):
        super().setUp()
        self.l = self.make([vm(100, "api", tags="lab-managed")])
        self.sent, self.reply = [], (0, "/home/me/app\n", "")
        self.l.runner.vm = lambda ip, key, command, data=b"", **kw: self.sent.append(data.decode()) or self.reply

    def start(self, *argv, cmd=None):
        a = lab.build_parser().parse_args(["agent", "start", *argv])
        a.cmd = cmd
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.l.cmd_agent(a)
        return out.getvalue().strip()

    def variables(self):
        head = self.sent[-1].rsplit(lab.VM_PATH, 1)[0]
        return dict(x.split("=", 1) for x in lab.shlex.split(head) if "=" in x)

    def test_start_passes_the_command_through(self):
        command = ["claude", "--dangerously-skip-permissions", "--model", "a b"]
        sid = self.start("api", "fix it", "--dir", "app", "--worktree", "fix/it", cmd=command)
        self.assertRegex(sid, "^[0-9a-f]{8}$")
        env = self.variables()
        self.assertEqual(lab.base64.b64decode(env["COMMAND"]).decode().split("\0")[:-1], command)
        self.assertEqual((env["AGENT"], env["DIR"], env["WORKTREE"], env["PROMPT"]), ("claude", "app", "fix/it", "fix it"))
        self.assertEqual(self.l.known_agents(), {sid: "api"})
        with mock.patch("sys.stdin", io.StringIO("from stdin\n")):
            self.start("api")
        self.assertEqual(self.variables()["PROMPT"], "from stdin\n")
        self.start("api", "x", "--dir", os.path.expanduser("~/code/app"))  # what an unquoted ~ becomes
        self.assertEqual(self.variables()["DIR"], "~/code/app")

    def test_main_accepts_options_after_the_dashes(self):
        seen = []
        with mock.patch.object(lab.Lab, "cmd_agent", lambda self, a: seen.append(a)):
            lab.main(["agent", "start", "api", "hi", "--", "codex", "--sandbox", "x"], runner=self.l.runner)
        self.assertEqual((seen[0].target, seen[0].text, seen[0].cmd), ("api", ["hi"], ["codex", "--sandbox", "x"]))

    def test_start_refuses(self):
        for argv, cmd, why in ((["api", "x"], ["vim"], "must start with"), (["api", "x", "--base", "main"], None, "--worktree"),
                               (["api", "x", "--worktree", "../x"], None, "worktree name"),
                               (["api", "x", "--worktree", "a/../../x"], None, "worktree name"),
                               (["api", "x", "--worktree", "a", "--base=-f"], None, "base"), ([], None, "usage")):
            with self.assertRaisesRegex(lab.LabError, why):
                self.start(*argv, cmd=cmd)
        self.assertEqual(self.sent, [])

    def test_events_look_the_same_for_both_agents(self):
        def kinds(*rows):
            return [e for r in rows for e in lab.agent_events(json.dumps(r))]
        self.assertEqual(kinds(
            {"type": "system", "subtype": "init"},
            {"type": "assistant", "message": {"content": [{"type": "thinking"}, {"type": "text", "text": "hi"}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": [{"type": "text", "text": "a"}]}]}},
            {"type": "result", "subtype": "success", "result": "hi"},
            {"type": "result", "subtype": "error_max_turns", "is_error": True}),
            [("message", "hi"), ("tool", "Bash: ls"), ("tool_result", "a"), ("result", "hi"), ("error", "error_max_turns")])
        item = lambda t, **kw: {"type": t, "item": kw}
        self.assertEqual(kinds(
            {"type": "thread.started", "thread_id": "x"},
            item("item.started", type="command_execution", command="ls"),
            item("item.completed", type="command_execution", command="ls", aggregated_output="a", exit_code=1),
            item("item.completed", type="tool_call", tool="exec"),
            item("item.completed", type="agent_message", text="hi"),
            {"type": "turn.failed", "error": {"message": "limit"}}),
            [("tool", "Bash: ls"), ("tool_error", "a"), ("message", "hi"), ("error", "limit")])
        self.assertEqual(lab.agent_events("not json") + lab.agent_events("[1]"), [])

    def show(self, rows, *argv):
        sid = "0123abcd"
        self.l.remember_agent(sid, {"name": "api"})
        self.l.agent_lines = lambda v, i, since, follow: ((n, json.dumps(r)) for n, r in enumerate(rows, 1) if n > since)
        a = lab.build_parser().parse_args(["agent", argv[0], "0123", *argv[1:]])
        a.cmd, self.out = None, io.StringIO()
        with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(io.StringIO()):
            return self.l.cmd_agent(a)

    def test_exit_codes_and_answers(self):
        turn = lambda n: {"type": "lab.turn", "turn": n}
        end = lambda code: {"type": "lab.turn_end", "exit": code, "stderr": "boom" if code else ""}
        say = lambda x: {"type": "assistant", "message": {"content": [{"type": "text", "text": x}]}}
        good = [turn(1), say("first"), end(0)]
        self.assertEqual(self.show(good, "wait"), 0)
        self.assertEqual(self.out.getvalue(), "first\n")
        self.assertEqual(self.show(good + [turn(2), end(1)], "wait"), 1)
        self.assertEqual(self.out.getvalue(), "exit 1: boom\n")  # not the earlier answer
        self.assertEqual(self.show(good + [turn(2), {"type": "lab.stopped"}], "wait"), 1)
        self.assertEqual(self.show(good + [turn(2)], "events"), 0)
        self.show(good, "events", "--json", "--since", "1")
        self.assertEqual([json.loads(x) for x in self.out.getvalue().splitlines()],
                         [{"n": 2, "kind": "message", "text": "first"}, {"n": 3, "kind": "end", "text": ""}])

    def test_following_survives_a_lost_connection(self):
        started = []

        def popen(argv, **kw):
            started.append(argv[-1])
            text, rc = [("one\ntwo\ncut o", 255), ("cut off\n", 0)][len(started) - 1]
            return mock.Mock(stdout=io.StringIO(text), stderr=io.StringIO(""), **{
                "wait.return_value": rc, "poll.return_value": rc})
        with mock.patch.object(lab.subprocess, "Popen", popen), mock.patch.object(lab.time, "sleep"), \
                contextlib.redirect_stderr(io.StringIO()):
            got = list(self.l.agent_lines(self.l.find("api"), "0123abcd", 0, True))
        self.assertEqual(got, [(1, "one"), (2, "two"), (3, "cut off")])
        self.assertIn("FROM=3", started[1])

    def test_ls_and_lookup(self):
        self.reply = (0, "0123abcd\tdone\t2\t1700000000\tcodex\t/home/me/app\tfix it\n", "")
        self.assertEqual(self.call(self.l, "agent", "ls", "--json"), 0)
        d = json.loads(self.out.getvalue())[0]
        self.assertEqual((d["id"], d["on"], d["turns"], d["state"]), ("0123abcd", "api", 2, "done"))
        a = lab.argparse.Namespace(target="0123")
        self.assertEqual(self.l.find_agent(a)[1], "0123abcd")  # found by asking, then remembered
        self.assertEqual(self.l.known_agents(), {"0123abcd": "api"})
        a.target = "x;rm"
        with self.assertRaisesRegex(lab.LabError, "session ID"):
            self.l.find_agent(a)

    def test_scripts_parse(self):
        for name in dir(lab):
            if name.startswith("AGENT_") and name != "AGENT_HOME":
                p = lab.subprocess.run(["bash", "-n"], input=getattr(lab, name), text=True)
                self.assertEqual(p.returncode, 0, name)

    def test_every_connection_notices_a_dead_network(self):
        r = lab.Runner({"vm_user": "me"})
        self.assertIn("ServerAliveInterval=15", r.ssh_argv("pve1", "x"))
        self.assertIn("ServerAliveInterval=15", self.l.ssh_args(vm(1, "a"), "ssh-ed25519 K"))
        self.assertIn("ServerAliveInterval 15", lab.ssh_config("me", "h", "ssh-ed25519 K"))


class PlacementTest(Base):
    def new(self, l, *argv):
        with mock.patch.object(lab, "wait_for_ip", return_value=[]):
            self.call(l, "new", "x", *argv)
        return next(n for n, c in l.runner.calls if c[:2] == ["qm", "clone"])

    def make2(self, *vms, images=("pve1", "pve2")):
        l = self.make([vm(9001 + i, "lab-%d" % i, n, template=1, tags="lab-image") for i, n in enumerate(images)]
                      + list(vms))
        l.runner.ram = {"pve1": 60, "pve2": 60}
        return l

    def test_picks_the_node_with_most_room(self):
        self.assertEqual(self.new(self.make2()), "pve1")  # default_node wins a tie
        self.assertEqual(self.new(self.make2(vm(100, "a"))), "pve2")
        self.assertEqual(self.new(self.make2(vm(100, "a", status="stopped"))), "pve1")
        self.assertEqual(self.new(self.make2(vm(100, "a"), vm(101, "b", "pve2"), vm(102, "c", "pve2"))), "pve1")
        l = self.make2(vm(100, "a"))
        l.runner.ram["pve2"] = 30  # 12G of 30G left is less than 34G of 60G
        self.assertEqual(self.new(l), "pve1")

    def test_only_nodes_that_can_take_it(self):
        self.assertEqual(self.new(self.make2(vm(100, "a"), images=["pve1"])), "pve1")
        l = self.make2()
        del l.runner.ram["pve1"]  # cannot tell
        self.assertEqual(self.new(l), "pve2")
        self.assertEqual(self.new(self.make2(vm(100, "a")), "--node", "pve1"), "pve1")
        self.assertEqual(self.new(self.make2(vm(100, "a")), "--template", "9001"), "pve1")

    def test_refuses_when_full(self):
        big = [dict(vm(100, "a"), maxmem=45 << 30), dict(vm(101, "b", "pve2"), maxmem=44 << 30)]
        for argv in ([], ["--node", "pve1"]):
            l = self.make2(*big)
            with self.assertRaisesRegex(lab.LabError, "--force"):
                self.new(l, *argv)
            self.assertFalse([c for _, c in l.runner.calls if c[0] == "qm"])
        self.assertEqual(self.new(self.make2(*big), "--force"), "pve2")
        self.assertEqual(self.new(self.make2(*big), "--ram", "4G"), "pve2")
        self.assertEqual(self.new(self.make2(*big), "--no-start"), "pve2")  # takes no RAM while off

    def test_every_limit(self):
        def attempt(setup, *argv):
            l = self.make([vm(9001, "i", template=1, tags="lab-image")])
            setup(l)
            self.new(l, *argv)
        full = lambda n: lambda l: setattr(l.runner, "disk", n)
        attempt(full(79))
        self.assertNotIn("warning", self.err.getvalue())
        attempt(full(85))
        self.assertIn("tank on pve1 is 85% full", self.err.getvalue())
        for setup, argv, why in ((full(90), [], "disk"), (lambda l: None, ["--cores", "129"], "CPU"),
                                 (lambda l: None, ["--ram", "51G"], "RAM"),
                                 (lambda l: l.cfg.update(ram_ratio=0.1), [], "RAM"),
                                 (lambda l: l.runner.lxc.append({"status": "running", "maxmem": 45 << 30}), [], "RAM")):
            with self.assertRaisesRegex(lab.LabError, why):
                attempt(setup, *argv)
        attempt(lambda l: None, "--ram", "50G", "--cores", "128")  # exactly full
        attempt(lambda l: l.runner.ram.clear())
        self.assertIn("could not check", self.err.getvalue())

    def test_start(self):
        l = self.make([vm(100, "a", status="stopped"), dict(vm(101, "b"), maxmem=45 << 30)])
        with self.assertRaisesRegex(lab.LabError, "does not have room"):
            self.call(l, "start", "a")
        self.assertFalse([c for _, c in l.runner.calls if c[0] == "qm"])
        self.call(l, "start", "a", "--force")
        self.assertIn(("pve1", ["qm", "start", "100"]), l.runner.calls)

    def test_nodes(self):
        l = self.make2(vm(100, "a"))
        self.assertEqual(self.call(l, "nodes", "--json"), 0)
        a, b = json.loads(self.out.getvalue())
        self.assertEqual((a["running_vms"], a["more_vms"], b["more_vms"]), (1, 5, 6))
        self.call(l, "nodes")
        self.assertIn("8G of 50G", self.out.getvalue())

    def test_commands_take_turns(self):
        l = self.make([])
        l.cache = os.path.join(self.dir, "c", "vms.json")
        order = []

        def other():
            with l.one_at_a_time():
                order.append("second")
        with contextlib.redirect_stderr(io.StringIO()):
            with l.one_at_a_time():
                t = lab.threading.Thread(target=other)
                t.start()
                t.join(0.2)
                order.append("first")
            t.join(5)
        self.assertEqual(order, ["first", "second"])


class RunTest(Base):
    def run_on(self, l, *targets, cmd=("true",), **opts):
        a = lab.build_parser().parse_args(["run"] + list(targets))
        a.cmd = list(cmd)
        for k, v in opts.items():
            setattr(a, k, v)
        with mock.patch.object(lab.subprocess, "run", return_value=types.SimpleNamespace(returncode=7)) as r:
            rc = l.cmd_run(a)
        return rc, r.call_args[0][0]

    def test_one_vm(self):
        l = self.make([vm(100, "a")])
        rc, argv = self.run_on(l, "a", cmd=("grep", "a b", "f"))
        self.assertEqual(rc, 7)
        self.assertIn("KnownHostsCommand=/bin/echo lab-vm ssh-ed25519 HOSTKEY", argv)
        self.assertTrue(argv[-1].endswith("; grep 'a b' f"))
        self.assertTrue(self.run_on(l, "a", cmd=("ls | wc -l",))[1][-1].endswith("; ls | wc -l"))

    def test_node(self):
        l = self.make([])
        l.runner.target = lambda n: n
        self.assertEqual(self.run_on(l, "pve1", cmd=("zpool", "status"))[1][-2:], ["pve1", "zpool status"])

    def test_all_means_managed_and_running(self):
        l = self.make([vm(100, "a", tags="lab-managed"), vm(101, "b"),
                       vm(102, "c", status="stopped", tags="lab-managed")])
        self.assertIn("calvin@192.168.8.50", self.run_on(l, all=True)[1])
        with self.assertRaises(lab.LabError):
            self.run_on(l, "a", all=True)
        with self.assertRaises(lab.LabError):
            self.run_on(l)


class CopyTest(Base):
    def test_endpoints(self):
        self.assertEqual(lab.split_endpoint("api-1:x/y"), ("api-1", "x/y"))
        self.assertEqual(lab.split_endpoint("api-1:"), ("api-1", ""))
        self.assertEqual(lab.split_endpoint("./a:b"), (None, "./a:b"))
        self.assertEqual(lab.split_endpoint("file"), (None, "file"))

    def test_key_is_confined(self):
        line = lab.rrsync_line("ssh-ed25519 K x", "/home/c/my dir", "10.0.0.1", "lab-cp-1", now=0)
        self.assertEqual(line, 'restrict,from="10.0.0.1",expiry-time="197001010010Z",'
                               """command="rrsync -wo '/home/c/my dir'" ssh-ed25519 K lab-cp-1""")
        for bad in ('/a"b', "/a\nb", "/a\\b"):
            with self.assertRaises(lab.LabError):
                lab.rrsync_line("ssh-ed25519 K", bad, "10.0.0.1", "m")

    def test_refuses(self):
        l = self.make([vm(100, "a")])
        for src, dst in (("x", "y"), ("a:x", "a:y"), ("pve1:x", "a:y"), ("x", "nope:y")):
            with self.assertRaises(lab.LabError):
                self.call(l, "cp", src, dst)

    def test_scripts_parse(self):
        for script in (lab.COPY_TARGET, lab.COPY_ALLOW, lab.COPY_SEND, lab.GROW_ROOT):
            self.assertEqual(lab.subprocess.run(["bash", "-n"], input=script, text=True).returncode, 0)


class ProvisionTest(Base):
    def ready(self, **kw):
        l = self.make([vm(100, "a", **kw)])
        l.keys.add_claude("work", TOKEN)
        l.keys.add_codex("one", AUTH)
        l.keys.add_github("me", GH_TOKEN)
        return l

    def test_provision(self):
        l = self.ready(tags="mine")
        self.assertEqual(self.call(l, "provision", "a"), 0, self.err.getvalue())
        for ip, key, command, data in l.runner.vm_calls:
            self.assertEqual((ip, key), ("192.168.8.50", "ssh-ed25519 HOSTKEY"))
            self.assertNotIn(TOKEN, command)
            self.assertNotIn("r1", command)
        self.assertTrue(any("sr login claude work --token" in c and d == TOKEN for _, _, c, d in l.runner.vm_calls))
        self.assertEqual([d for _, _, c, d in l.runner.vm_calls if "gh auth login" in c], [GH_TOKEN])
        self.assertNotIn("gho_", str([c for _, _, c, _ in l.runner.vm_calls]) + str(self.chain.argv))
        with open(l.keys.index) as f:
            self.assertNotIn("gho_", f.read())
        self.assertEqual(l.runner.auth, AUTH)
        self.assertEqual([(k["title"], k["key"]) for k in self.gh_keys], [("lab/pve1/100/a", "ssh-ed25519 VMKEY")])
        self.assertIn(("pve1", ["qm", "set", "100", "--tags", "lab-managed;mine"]), l.runner.calls)
        self.assertNotIn(TOKEN, str(l.runner.calls) + self.out.getvalue() + self.err.getvalue())

        l.runner.auth = AUTH2  # refreshed on the VM; a second run must keep it
        self.assertEqual(self.call(l, "provision", "a"), 0)
        self.assertEqual(l.runner.auth, AUTH2)
        self.assertEqual(len(self.gh_keys), 1)

    def test_skill_fits_where_it_is(self):
        box = {"type": "machine", "name": "box", "address": "10.0.0.5"}
        here = lab.skill_text(vm(100, "api"), "api.lan")
        there = lab.skill_text(box, "box.x.ts.net", tailnet=True)
        for text in (here, there, lab.skill_text(box, "10.0.0.5")):
            self.assertTrue(text.startswith("---\nname: lab-environment\ndescription: "))
            self.assertIsNone(lab.re.search(r"@[A-Z]+@", text))
            self.assertIn(lab.SKILL_MARK, text)
        self.assertIn("http://api.lan:3000", here)
        self.assertIn("lab snap api create", here)
        self.assertNotIn("lab snap", there)
        self.assertIn("https://box.x.ts.net:3000", there)
        self.assertNotIn("tailscale serve", lab.skill_text(box, "10.0.0.5"))

    def test_skill_install_and_remove(self):
        def bash(script, **env):
            return lab.subprocess.run(["bash"], input=lab.script_with(script, MARK=lab.SKILL_MARK, **env), text=True, check=True,
                                      env={"HOME": self.dir, "PATH": "/usr/bin:/bin"}, stdout=lab.subprocess.PIPE).stdout

        def read(path):
            with open(path) as f:
                return f.read()
        files = [os.path.join(self.dir, d, "skills/lab-environment/SKILL.md") for d in (".claude", ".codex")]
        os.makedirs(os.path.dirname(files[1]))
        with open(files[1], "w") as f:
            f.write("mine")
        for text in ("one", "two"):
            self.assertIn("keeping", bash(lab.SKILL_INSTALL, SKILL=lab.SKILL_MARK + text))
        self.assertEqual([read(f) for f in files], [lab.SKILL_MARK + "two", "mine"])
        bash(lab.SKILL_REMOVE)
        self.assertEqual([os.path.exists(f) for f in files], [False, True])

    def test_tailnet_name(self):
        tool = os.path.join(self.dir, "tailscale")
        with open(tool, "w") as f:
            f.write("#!/bin/sh\ncat <<'E'\n{\n  \"Self\": {\n    \"DNSName\": \"box.x.ts.net.\",\n    \"OS\": \"linux\"\n  }\n}\nE\n")
        os.chmod(tool, 0o755)
        p = lab.subprocess.run(["bash"], input=lab.TAILNET_NAME, text=True, stdout=lab.subprocess.PIPE,
                               env={"PATH": self.dir + ":/usr/bin:/bin"})
        self.assertEqual(p.stdout, "box.x.ts.net\n")

    def test_scripts_parse(self):
        for s in (lab.SETUP_SCRIPT, lab.SR_RELEASE_SCRIPT, lab.SR_TIDY, lab.SKILL_INSTALL, lab.SKILL_REMOVE,
                  lab.TAILNET_NAME, lab.REGISTER_NAME):
            self.assertEqual(lab.subprocess.run(["bash", "-n"], input=s, text=True).returncode, 0)

    def test_missing_keys_do_not_stop_the_rest(self):
        l = self.make([vm(100, "a")])
        self.assertEqual(self.call(l, "provision", "a"), 1)
        self.assertIn("lab keys setup", self.err.getvalue())
        self.assertEqual(len(self.gh_keys), 1)

    def test_failed_copy_frees_the_codex_login(self):
        l = self.ready()
        l.runner.fail = ".auth.new"
        self.assertEqual(self.call(l, "provision", "a"), 1)
        self.assertIsNone(l.keys.load()["codex"]["one"])

    def shared(self, *logins, **cfg):
        """VMs a, b and c, each with its own auth.json."""
        l = self.make([vm(100, "a"), vm(101, "b"), vm(102, "c")])
        l.cfg.update(cfg)
        self.auth = {}
        for name, text in logins:
            l.keys.add_codex(name, text)

        def connect(v):
            def run(what, command, data=b"", **kw):
                if v["name"] in self.down:
                    raise lab.LabError("down")
                if ".auth.new" in command:
                    self.auth[v["name"]] = data
                return self.auth.get(v["name"], "")
            return run
        self.down = set()
        l.connect = connect

        def give(name, want=None):
            v = l.find(name)
            with contextlib.redirect_stderr(io.StringIO()):
                l.give_codex(v, connect(v), want)
        return l, give

    @staticmethod
    def login(when, account="me"):
        return json.dumps({"tokens": {"refresh_token": when, "account_id": account}, "last_refresh": when})

    def test_vms_share_the_newest_codex_login(self):
        old, new = self.login("2026-01-01"), self.login("2026-01-09")
        l, give = self.shared(("one", old), ("two", old))
        give("a")
        self.auth["a"] = new  # renewed there
        give("b")
        self.assertEqual((self.auth["b"], l.keys.load()["codex"]), (new, {"one": ["pve1/100", "pve1/101"], "two": None}))
        self.auth["b"] = newest = self.login("2026-01-17")
        give("a")  # provision repairs the one left behind
        self.assertEqual((self.auth["a"], l.keys.codex_text("one")), (newest, newest))
        self.down = {"b"}
        give("a")  # another VM being off does not matter
        l.keys.return_codex("one", None, "pve1/101")
        self.assertEqual(l.keys.load()["codex"]["one"], "pve1/100")
        l.keys.return_codex("one", old, "pve1/100")
        self.assertIsNone(l.keys.load()["codex"]["one"])

    def test_signing_in_again_reaches_every_vm(self):
        l, give = self.shared(("one", self.login("2026-01-01")))
        give("a"), give("b")
        again = self.login("2026-02-01")
        l.keys.add_codex("one", again)
        self.assertEqual(l.keys.load()["codex"]["one"], ["pve1/100", "pve1/101"])
        give("a"), give("b")
        self.assertEqual(self.auth, {"a": again, "b": again})

    def test_own_codex_login(self):
        l, give = self.shared(("one", self.login("2026-01-01")))
        give("a"), give("b")
        with mock.patch("sys.stdin", io.StringIO()), self.assertRaisesRegex(lab.LabError, "keys add codex"):
            give("b", "own")
        self.assertEqual(l.keys.load()["codex"], {"one": ["pve1/100", "pve1/101"]})
        l.keys.add_codex("two", self.login("2026-01-02"))
        give("b", "own")
        self.assertEqual(self.auth["b"], self.login("2026-01-02"))
        give("c")  # does not get the one that is not shared
        self.assertEqual(l.keys.load()["codex"], {"one": ["pve1/100", "pve1/102"], "two": {"own": "pve1/101"}})
        give("b")
        self.assertEqual(l.keys.codex_lease("pve1/101"), "two")
        give("b", "shared")
        self.assertEqual(l.keys.load()["codex"], {"one": ["pve1/100", "pve1/102", "pve1/101"], "two": None})

    def test_own_without_another_login(self):
        l, give = self.shared(("one", self.login("2026-01-01")))
        give("a"), give("a", "own")  # it was the only user anyway
        self.assertEqual(l.keys.load()["codex"], {"one": {"own": "pve1/100"}})
        with self.assertRaises(lab.LabError):
            give("b")
        give("a", "shared"), give("b")
        self.assertEqual(l.keys.load()["codex"], {"one": ["pve1/100", "pve1/101"]})

    def test_sharing_can_be_turned_off(self):
        l, give = self.shared(("one", self.login("2026-01-01")), share_codex=False)
        give("a")
        with self.assertRaises(lab.LabError):
            give("b")
        give("b", "shared")
        self.assertEqual(l.keys.load()["codex"], {"one": ["pve1/100", "pve1/101"]})

    def test_a_login_made_by_hand_is_kept(self):
        l, give = self.shared(("one", self.login("2026-01-01")))
        self.auth["a"] = mine = self.login("2025-01-01", "other")
        give("a")
        self.assertEqual((self.auth["a"], l.keys.load()["codex"]), (mine, {"one": None}))
        with self.assertRaisesRegex(lab.LabError, "by hand"):
            give("a", "shared")
        give("b")
        self.auth["b"] = mine
        give("b")
        self.assertEqual(self.auth["b"], mine)

    def test_rm_takes_keys_back(self):
        l = self.ready(tags="lab-managed")
        self.call(l, "provision", "a")
        l.runner.auth = AUTH2
        self.gh_keys.append({"id": 999, "title": "laptop", "key": "k"})
        self.call(l, "rm", "a", "--force")
        self.assertEqual(l.keys.lend_codex("x"), ("one", AUTH2))
        self.assertEqual([k["title"] for k in self.gh_keys], ["laptop"])

    def test_rm_of_stopped_vm_sets_login_aside(self):
        l = self.ready(status="stopped", tags="lab-managed")
        l.keys.lend_codex("pve1/100")
        self.call(l, "rm", "a", "--force")
        self.assertEqual(l.keys.load()["codex"]["one"], "stale")
        self.assertTrue(any(c[1:2] == ["destroy"] for _, c in l.runner.calls))

    def test_upgrade_all(self):
        l = self.make([vm(100, "a", tags="lab-managed"), vm(101, "b"),
                       vm(102, "c", status="stopped", tags="lab-managed")])
        self.assertEqual(self.call(l, "upgrade", "--all"), 0)
        ups = [c for _, _, c, _ in l.runner.vm_calls if c.endswith("sr upgrade")]
        self.assertEqual(len(ups), 1)
        with self.assertRaises(lab.LabError):
            self.call(l, "upgrade")


if __name__ == "__main__":
    unittest.main()
