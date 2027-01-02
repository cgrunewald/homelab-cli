import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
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


RealRunner = lab.Runner  # some tests replace it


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
                                  {"name": "eth0", "ip-addresses": addr("192.0.2.50")}]), ""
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
        return "192.0.2.11"

    def domain_name(self, node):
        return None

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


def setUpModule():
    """No test writes to the log of the person who runs it."""
    d = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(d.cleanup)
    env = mock.patch.dict(os.environ, XDG_STATE_HOME=d.name)
    env.start()
    unittest.addModuleCleanup(env.stop)


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name
        self.pub = os.path.join(d.name, "id.pub")
        with open(self.pub, "w") as f:
            f.write("ssh-ed25519 MAC me\n")
        self.gh_keys, self.gh_calls = [], []

    def make(self, vms, **settings):
        cfg = dict(lab.DEFAULTS, **dict(dict(nodes=["pve1", "pve2"], vm_user="me", ssh_pubkeys=[self.pub],
                                             provision=list(lab.PROVISION)), **settings))
        l = lab.Lab(cfg, runner=FakeRunner(vms))
        self.chain = FakeKeychain()
        l.keys = lab.Keys(os.path.join(self.dir, "keys"), run=self.chain, store="keychain")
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


class ConfigTest(Base):
    # A config file written when these were the defaults; it must keep meaning the same.
    OLD = {"nodes": ["pve1", "pve2", "pve3"], "ssh_user": None, "vm_user": "me", "default_template": 9000,
           "default_node": "pve1", "connect_timeout": 2, "ssh_pubkeys": ["~/.ssh/id_ed25519.pub"],
           "image_url": "https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img",
           "image_packages": ["qemu-guest-agent", "git", "gh", "curl", "jq", "ripgrep", "tmux", "unzip", "xz-utils",
                              "build-essential", "python3-venv", "docker.io", "rsync"],
           "node_major": 24, "reserve_ram": "10G", "ram_ratio": 1, "cpu_ratio": 4, "disk_warn": 80, "disk_max": 90,
           "share_codex": True, "domain": "lan"}

    def setUp(self):
        super().setUp()
        self.path = os.path.join(self.dir, "lab", "config.json")
        for p in (mock.patch.dict(os.environ, {"LAB_CONFIG": self.path, "HOME": self.dir}),
                  mock.patch.object(lab.getpass, "getuser", return_value="local")):
            p.start()
            self.addCleanup(p.stop)
        for k in ("LAB_NODES", "LAB_SSH_USER", "LAB_VM_USER"):
            os.environ.pop(k, None)

    def write(self, data):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def read(self):
        with open(self.path) as f:
            return json.load(f)

    def load(self, data=None, env=None, flags=None):
        if data is not None:
            self.write(data)
        self.err = io.StringIO()
        with contextlib.redirect_stderr(self.err):
            return lab.load_config(env=env or {}, flags=flags)

    def main(self, *argv, vms=(), machines=()):
        """The whole program, with a fake runner."""
        self.runner = getattr(self, "runner", None) or FakeRunner(list(vms))
        if machines:
            lab.write_private(os.path.join(os.path.dirname(self.path), "machines.json"), json.dumps(list(machines)))
        self.out, self.err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.err):
            return lab.main(list(argv), runner=self.runner)


class SettingsTest(ConfigTest):
    def test_defaults_name_nobody(self):
        cfg = self.load()
        self.assertEqual(cfg, lab.DEFAULTS)
        want = {"nodes": [], "ssh_user": None, "vm_user": None, "default_node": None, "default_template": 9000,
                "pool": "tank", "bridge": "vmbr0", "vlan": None, "vm_cores": 4, "vm_ram": "8G", "vm_disk": "60G",
                "domain": "lan", "provision": [], "secret_store": "auto"}
        self.assertEqual({k: cfg[k] for k in want}, want)
        self.assertEqual(lab.vm_user(cfg), "local")
        cfg["nodes"].append("x")
        self.assertEqual(lab.DEFAULTS["nodes"], [])

    def test_old_file_means_the_same(self):
        cfg = self.load(self.OLD)
        self.assertEqual({k: cfg[k] for k in self.OLD}, self.OLD)
        self.assertEqual(self.err.getvalue(), "")
        self.assertEqual(lab.vm_user(cfg), "me")

    def test_every_key_can_be_set(self):
        for key, value in dict(self.OLD, pool="fast.pool-1", bridge="vmbr1.20", vlan=4094, vm_cores=2, vm_ram="2048M",
                               vm_disk="100G", provision=["github", "codex"], secret_store="file",
                               ssh_user="root", ssh_pubkeys=["~/k.pub"], image_packages=["git"], node_major=22,
                               reserve_ram="4G", share_codex=False, default_node="pve2", domain="home.arpa").items():
            with self.subTest(key):
                self.assertEqual(self.load({key: value})[key], value)
        self.assertEqual(set(lab.CONFIG), set(lab.DEFAULTS))

    def test_old_spellings_still_work(self):
        self.assertEqual(self.load({"nodes": "pve1, pve2"})["nodes"], ["pve1", "pve2"])
        self.assertEqual(self.load({"ram_ratio": "1.5", "node_major": "22"})["ram_ratio"], 1.5)
        cfg = self.load({"ssh_user": "", "vm_user": "", "default_node": "", "domain": ""})
        self.assertEqual([cfg[k] for k in ("ssh_user", "vm_user", "default_node", "domain")], [None] * 4)

    def test_precedence(self):
        env = {"LAB_NODES": "b,c", "LAB_SSH_USER": "envroot", "LAB_VM_USER": "envme"}
        file = {"nodes": ["a"], "ssh_user": "fileroot", "vm_user": "fileme"}
        get = lambda cfg: (cfg["nodes"], cfg["ssh_user"], cfg["vm_user"])
        self.assertEqual(get(self.load(file)), (["a"], "fileroot", "fileme"))
        self.assertEqual(get(self.load(file, env)), (["b", "c"], "envroot", "envme"))
        self.assertEqual(get(self.load(file, env, {"nodes": "d", "ssh_user": "flag"})), (["d"], "flag", "envme"))
        self.assertIsNone(self.load(file, dict(env, LAB_SSH_USER=""))["ssh_user"])
        self.assertIsNone(self.load(file, env, {"ssh_user": ""})["ssh_user"])
        self.assertEqual(get(self.load(file, {}, {"nodes": None, "ssh_user": None})), (["a"], "fileroot", "fileme"))

    def test_unknown_key_warns_once(self):
        cfg = self.load({"defualt_node": "pve1", "zzz": 1, "nodes": ["pve1"]})
        said = self.err.getvalue().splitlines()
        self.assertEqual(len(said), 2)
        self.assertIn("'defualt_node'", said[0])
        self.assertIn("default_node", said[0].replace("defualt_node", ""))
        self.assertIn(self.path, said[0])
        self.assertIn("'zzz'", said[1])
        self.assertNotIn("did you mean", said[1])
        self.assertNotIn("zzz", cfg)
        self.assertEqual(self.main("keys"), 0)
        self.assertEqual(self.err.getvalue().count("defualt_node"), 1)

    def test_completion_never_warns(self):
        self.write({"nodes": ["pve1"], "zzz": 1})
        self.assertEqual(self.main("__complete", "fish", "ls", "--node", ""), 0)
        self.assertIn("pve1", self.out.getvalue())
        self.assertEqual(self.err.getvalue(), "")

    def test_wrong_values(self):
        bad = {"nodes": [5, ["a b"], ["-oProxyCommand=x"], ["pve1\n"], {}, [1]], "ssh_user": ["-x", 1, "a b"],
               "vm_user": ["a;b", True, "-x"], "default_node": [1, "-x"], "default_template": ["x", 99, True, 9000.5, None],
               "pool": ["", "a b", "-f", "$(x)", "tank\n", None, "a/b", 5], "bridge": ["", "vmbr0,tag=1", "-x", None],
               "vlan": [0, 4095, "x", True, 1.5], "vm_cores": [0, "x", None, True], "vm_ram": ["8", "x", None, True, 0],
               "vm_disk": ["x", "1G", None, "60G;id"], "domain": [".lan", "a b", 5, "lan."],
               "provision": ["github", ["gitlab"], [["github"]], None], "secret_store": ["vault", None, []],
               "log": ["loud", None, True],
               "connect_timeout": [0, "x"], "ssh_pubkeys": ["a.pub", [1]], "image_url": ["", "-o x", 5],
               "image_packages": ["git", ["a b"], ["--x"]], "node_major": [0, "x"], "reserve_ram": ["x", None],
               "ram_ratio": [0, "x", True], "cpu_ratio": [None, -1], "disk_warn": ["x", -1], "disk_max": [[]],
               "share_codex": ["yes", 1]}
        self.assertEqual(set(bad), set(lab.DEFAULTS))
        for key, values in bad.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(lab.LabError) as e:
                    self.load({key: value})
                self.assertIn('"%s"' % key, str(e.exception))
                self.assertIn(self.path, str(e.exception))
        with self.assertRaisesRegex(lab.LabError, "disk_max"):
            self.load('{"disk_max": NaN}')
        with self.assertRaisesRegex(lab.LabError, "LAB_VM_USER"):
            self.load({}, {"LAB_VM_USER": "a b"})
        with self.assertRaisesRegex(lab.LabError, "--nodes"):
            self.load({}, {}, {"nodes": "-x"})
        for text in ("[]", "{"):
            with self.assertRaisesRegex(lab.LabError, "config"):
                self.load(text)
        self.assertEqual(self.main("ls"), 1)
        self.assertTrue(self.err.getvalue().startswith("lab: "))

    def test_local_user_that_cannot_be_a_vm_user(self):
        for kw in ({"return_value": "Some One"}, {"side_effect": KeyError("uid")}, {"side_effect": OSError()}):
            with mock.patch.object(lab.getpass, "getuser", **kw), self.assertRaisesRegex(lab.LabError, "vm_user"):
                lab.vm_user({"vm_user": None})

    def test_no_text_assumes_a_mac(self):
        with open(os.path.join(HERE, "lab")) as f:
            self.assertEqual([x for x in f if lab.re.search(r"\b(this|the|their|your) Mac\b", x)], [])

    def test_help_and_errors_name_nobody(self):
        texts = [lab.build_parser().format_help()]
        sub = next(x for x in lab.build_parser()._actions if isinstance(x, lab.argparse._SubParsersAction))
        texts += [sp.format_help() for sp in sub.choices.values()]
        self.assertNotRegex("".join(texts), r"pve\d")


class UpgradeTest(ConfigTest):
    """Files, Keychain items and VMs of version 0.3.3 work as they are."""
    BOX = {"id": "b0", "name": "box", "type": "machine", "address": "192.0.2.9", "user": "me", "port": 22,
           "host_key": "ssh-ed25519 AAAA", "tags": "lab-managed", "note": "", "added": ["gh", "claude/work"]}
    INDEX = {"claude": ["work"], "github": "me", "secrets": {"ONE": {"4793d38e-fb8c-41a3-bdef-cdea0160d949": "a"}},
             "codex": {"one": ["pve1/100", "machine/b0"], "two": {"own": "pve1/101"}, "three": "pve1/102",
                       "four": None, "five": "stale"}}

    def setUp(self):
        super().setUp()
        self.write(dict(self.OLD, provision=["github", "claude", "codex"]))
        home = os.path.dirname(self.path)
        files = {"keys/index.json": self.INDEX, "machines.json": [self.BOX], "agents.json": {"3fa9c1d2": "a"},
                 "nodes.json": {"pve3": {"address": "192.0.2.13", "vms": ["far"]}}}
        files.update({"keys/codex/%s.json" % n: json.loads(AUTH) for n in self.INDEX["codex"]})
        for name, data in files.items():
            lab.write_private(os.path.join(home, name), json.dumps(data))
        self.chain, self.gh_keys = FakeKeychain(), [{"id": 7, "title": "lab/pve1/100/a", "key": "k"}]
        self.chain.items.update({"work": TOKEN, "vms": GH_TOKEN, "ONE": "dg=="})
        self.runner = FakeRunner([vm(100, "a", tags="lab-managed"), vm(101, "b", tags="lab-managed")])
        for p in (mock.patch.object(lab, "gh", self.gh), mock.patch.object(lab.sys, "platform", "darwin")):
            p.start()
            self.addCleanup(p.stop)

    def test_files_and_items(self):
        l = lab.Lab(self.load(), runner=self.runner)
        l.keys.store.run = self.chain
        self.assertEqual({k: v for k, v in l.keys.load().items() if k in self.INDEX}, self.INDEX)
        self.assertEqual((l.keys.claude_token("work"), l.keys.github_token(), l.keys.secret("ONE")), (TOKEN, GH_TOKEN, b"v"))
        self.assertEqual([x[3] for x in self.chain.argv], ["lab-claude", "lab-github", "lab-secret"])
        self.assertEqual(l.machines.all(), [self.BOX])
        a = lab.build_parser().parse_args(["agent", "events", "3fa9"])
        v, sid = l.find_agent(a)
        self.assertEqual((v["name"], sid), ("a", "3fa9c1d2"))
        l.remember_nodes(lab.node_memory_path())
        self.assertEqual(self.runner.last_address, {"pve3": "192.0.2.13"})

    def test_rm_takes_back_what_the_old_version_gave(self):
        self.assertEqual(self.main("rm", "a", "--force"), 0, self.err)
        self.assertEqual(self.gh_keys, [])
        d = lab.Keys().load()
        self.assertEqual((d["codex"]["one"], d["codex"]["two"], d["secrets"]), ("machine/b0", {"own": "pve1/101"}, {"ONE": {}}))


class NoNodesTest(ConfigTest):
    BOX = {"id": "box-id", "name": "box", "type": "machine", "address": "192.0.2.9", "user": "me", "port": 22,
           "host_key": "ssh-ed25519 AAAA", "tags": "", "note": "", "added": []}

    def test_commands_that_need_a_node_say_what_to_do(self):
        for argv in (["ls"], ["load"], ["ls", "--type", "vm"], ["ls", "--node", "pve1"], ["nodes"], ["new", "x"],
                     ["new", "x", "--node", "pve1"], ["image", "build"], ["image", "ls"], ["bootstrap", "pve1"],
                     ["info", "x"], ["ssh", "x"], ["run", "x", "--", "true"], ["start", "x"], ["stop", "x"], ["rm", "x"],
                     ["resize", "x", "--cores", "2"], ["reboot", "x"], ["snap", "x"], ["tag", "x"], ["note", "x"],
                     ["shutdown"], ["reboot"],
                     ["provision", "x"], ["cp", "x:a", "b"], ["desktop", "x"], ["info", "x", "--node", "pve1"]):
            with self.subTest(argv):
                self.assertEqual(self.main(*argv), 1)
                self.assertIn("no nodes configured; run: lab init", self.err.getvalue())
        self.assertEqual(self.runner.calls + self.runner.scripts, [])

    def test_machines_work_alone(self):
        self.assertEqual(self.main("ls", machines=[self.BOX]), 0)
        self.assertIn("box", self.out.getvalue())
        self.assertEqual(self.err.getvalue(), "")
        for argv in (["machine", "ls"], ["load"], ["ls", "--json"], ["info", "box"], ["tag", "box", "+x"], ["agent", "ls"],
                     ["upgrade", "--all"], ["keys"], ["secrets"]):
            with self.subTest(argv):
                self.main(*argv)
                self.assertNotIn("no nodes", self.err.getvalue())
        with mock.patch.object(lab.os, "execvp") as ssh:
            self.main("ssh", "box")
        self.assertIn("me@192.0.2.9", ssh.call_args[0][1])
        with mock.patch.object(lab.subprocess, "run", return_value=types.SimpleNamespace(returncode=0)) as run:
            self.assertEqual(self.main("run", "box", "--", "true"), 0)
        self.assertIn("me@192.0.2.9", run.call_args[0][0])
        self.assertEqual(self.main("ls", "--type", "vm"), 1)
        self.assertEqual(self.main("ssh", "bxo"), 1)
        self.assertIn("no machine named 'bxo'", self.err.getvalue())

    def test_completion(self):
        for words in ([""], ["ssh", ""], ["ls", "--node", ""], ["new", "x", "--template", ""], ["ls", "--tag", ""],
                      ["image", "build", "--storage", ""], ["info", ""], ["cp", ""], ["init", "--provision", ""]):
            with self.subTest(words):
                self.assertEqual(self.main("__complete", "bash", *words, machines=[self.BOX]), 0)
        self.assertEqual(self.main("__complete", "bash", "ssh", ""), 0)
        self.assertIn("box", self.out.getvalue())
        self.assertEqual(self.runner.calls, [])

    def test_storage_completion_without_a_default_node(self):
        self.write({"nodes": ["pve2"]})
        self.main("__complete", "bash", "image", "build", "--storage", "")
        self.assertIn("tank", self.out.getvalue())
        self.assertEqual({n for n, _ in self.runner.calls}, {"pve2"})


class InitTest(ConfigTest):
    OK = "0\n%s\npve-manager/9.1.1/abc (running kernel: 6.17)\n"

    def setUp(self):
        super().setUp()
        self.runner = FakeRunner([])
        self.answers = {}
        self.asked = []
        self.runner.run = lambda node, argv, **kw: self.answers.get(node, (0, self.OK % node, ""))

    def init(self, *argv, typed=None):
        """typed: answers in order; None means there is no terminal."""
        left = list(typed or [])

        def answer(prompt=""):
            self.asked.append(prompt)
            if not left:
                raise EOFError
            return left.pop(0)
        with mock.patch("sys.stdin", mock.Mock(isatty=lambda: typed is not None)), \
                mock.patch("builtins.input", answer):
            rc = self.main("init", *argv)
        self.assertEqual(left, [])
        return rc

    def test_fresh(self):
        self.assertEqual(self.init(typed=["pve1, pve2", "", "", "", ""]), 0, self.err.getvalue())
        self.assertEqual(self.read(), {"nodes": ["pve1", "pve2"], "domain": None})
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["config.json"])
        self.assertIn("pve1: ok, Proxmox 9.1.1", self.out.getvalue())
        self.assertIn("local", "".join(self.asked))
        for part in ("github", "claude", "codex"):
            self.assertRegex(self.out.getvalue(), r"(?m)^ +%s +\S.*VM" % part)
        self.assertIn('"nodes": ["pve1", "pve2"]', " ".join(self.out.getvalue().split()).replace("[ ", "[").replace(" ]", "]"))

    def test_every_answer(self):
        self.assertEqual(self.init(typed=["pve1", "root", "me", "home.arpa", "codex, github"]), 0)
        self.assertEqual(self.read(), {"nodes": ["pve1"], "ssh_user": "root", "vm_user": "me", "domain": "home.arpa",
                                       "provision": ["github", "codex"]})
        self.assertIn("next: lab keys setup, then: lab image build", self.out.getvalue())

    def test_asks_again_after_a_bad_answer(self):
        self.assertEqual(self.init(typed=["-x", "pve1", "", "a b", "me", "", "gitlab", "github"]), 0)
        self.assertEqual(self.read(), {"nodes": ["pve1"], "vm_user": "me", "domain": None, "provision": ["github"]})

    def test_flags(self):
        self.assertEqual(self.init("--nodes", "pve1,pve2", "--vm-user", "me", "--domain", "", "--provision",
                                   "claude", "--yes"), 0)
        self.assertEqual(self.read(), {"nodes": ["pve1", "pve2"], "vm_user": "me", "domain": None, "provision": ["claude"]})
        self.assertEqual(self.asked, [])
        self.assertEqual(self.main("--nodes", "pve3", "--ssh-user", "root", "init", "--yes"), 0)
        self.assertEqual(self.read(), {"nodes": ["pve3"], "ssh_user": "root", "vm_user": "me", "domain": None,
                                       "provision": ["claude"]})
        for bad in (["--provision", "gitlab"], ["--domain", ".x"], ["--vm-user", "a b"], ["--nodes", "a;b"]):
            self.assertEqual(self.init("--yes", *bad), 1)
        self.assertEqual(self.read()["nodes"], ["pve3"])

    def test_a_flag_answers_its_question(self):
        self.assertEqual(self.init("--nodes", "pve1", "--domain", "lan", typed=["", "", ""]), 0)
        self.assertEqual(self.read(), {"nodes": ["pve1"]})

    def test_yes_alone_keeps_the_defaults(self):
        self.assertEqual(self.init("--yes"), 0)
        self.assertEqual(self.read(), {})

    def test_without_a_terminal(self):
        self.assertEqual(self.init("--nodes", "pve1"), 1)
        self.assertIn("--yes", self.err.getvalue())
        self.assertEqual(self.asked, [])
        self.assertFalse(os.path.exists(self.path))

    def test_end_of_input_changes_nothing(self):
        self.assertEqual(self.init(typed=["pve1"]), 1)
        self.assertFalse(os.path.exists(self.path))

    def test_existing_answers_are_the_defaults(self):
        before = dict(self.OLD, future_key={"a": 1}, nodes="pve1,pve2")
        self.write(before)
        self.assertEqual(self.init(typed=["", "", "", "", ""]), 0)
        self.assertEqual(self.read(), before)
        self.assertIn("lan", "".join(self.asked))
        self.assertEqual(self.err.getvalue().count("future_key"), 1)

        self.assertEqual(self.init(typed=["pve1 pve4", "", "", "none", "claude", "y"]), 0)
        self.assertEqual(self.read(), dict(before, nodes=["pve1", "pve4"], domain=None, provision=["claude"]))
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_asks_before_replacing(self):
        self.write(self.OLD)
        for no in ("", "n"):
            self.assertEqual(self.init(typed=["pve9", "", "", "", "", no]), 1)
            self.assertEqual(self.read(), self.OLD)

    def test_a_value_set_back_to_its_default_is_left_out(self):
        self.write({"nodes": ["pve1"], "provision": ["github"], "ssh_user": "root"})
        self.assertEqual(self.init(typed=["", "none", "", "", "none", "y"]), 0)
        self.assertEqual(self.read(), {"nodes": ["pve1"]})

    def test_environment_is_not_saved(self):
        with mock.patch.dict(os.environ, LAB_NODES="pve7", LAB_VM_USER="x"):
            self.assertEqual(self.init(typed=["pve1", "", "", "lan", ""]), 0)
        self.assertEqual(self.read(), {"nodes": ["pve1"]})

    def test_node_that_does_not_fit_is_reported_and_saved(self):
        self.answers = {"down": (255, "", "ssh: connect to host down port 22: Operation timed out\n"),
                        "debian": (127, "0\ndebian\n", "sh: pveversion: not found\n"),
                        "alias": (0, self.OK % "pve8", ""), "user": (0, self.OK.replace("0", "1000", 1) % "user", "")}
        self.assertEqual(self.init("--nodes", "ok,down,debian,alias,user", "--yes"), 0)
        said = self.out.getvalue()
        for want in ("ok: ok", "down: .*timed out", "debian: .*not run Proxmox", "alias: .*calls itself pve8",
                     "user: .*not as root"):
            self.assertRegex(said, want)
        self.assertEqual(self.read()["nodes"], ["ok", "down", "debian", "alias", "user"])

    def test_the_check_uses_the_answers(self):
        seen = []

        def run(runner, node, argv, **kw):
            seen.append(runner.target(node))
            return 0, self.OK % node, ""
        with mock.patch.object(lab.Runner, "run", run), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(lab.main(["init", "--nodes", "pve1", "--ssh-user", "root", "--yes"]), 0)
        self.assertEqual(seen, ["root@pve1"])

    def test_link_to_a_file_elsewhere_is_kept(self):
        real = os.path.join(self.dir, "dotfiles.json")
        os.makedirs(os.path.dirname(self.path))
        os.symlink(real, self.path)
        self.assertEqual(self.init("--nodes", "pve1", "--yes"), 0)
        self.assertTrue(os.path.islink(self.path))
        self.assertEqual(self.read(), {"nodes": ["pve1"]})

    def test_unwritable(self):
        with mock.patch.object(lab, "write_private", side_effect=PermissionError("no")):
            self.assertEqual(self.init("--yes"), 1)
        self.assertIn("could not write", self.err.getvalue())

    def test_default_node_left_behind(self):
        self.write({"nodes": ["pve1"], "default_node": "pve1"})
        self.init("--nodes", "pve2", "--yes")
        self.assertIn("default_node", self.err.getvalue())


class NodeSettingsTest(ConfigTest):
    """The settings of new images and of bootstrap reach the scripts that run as root."""

    def qm(self, **settings):
        """The qm commands of an image build, from running its script with fake programs."""
        l = self.make([], **settings)
        self.assertEqual(self.call(l, "image", "build", "--node", "pve1"), 0)
        tools, work = os.path.join(self.dir, "tools"), os.path.join(self.dir, "work")
        shutil.rmtree(tools, ignore_errors=True)
        os.makedirs(tools)
        os.makedirs(work, exist_ok=True)
        fakes = {"mktemp": "echo '%s'" % work, "curl": "echo 'x *noble-server-cloudimg-amd64.img' > SHA256SUMS",
                 "sha256sum": "cat >/dev/null", "qemu-img": ":", "virt-customize": ":",
                 "qm": "python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' \"$@\" >> '%s/qm.log'" % tools}
        for name, body in fakes.items():
            with open(os.path.join(tools, name), "w") as f:
                f.write("#!/bin/sh\n%s\n" % body)
            os.chmod(os.path.join(tools, name), 0o755)
        p = lab.subprocess.run(["bash", "-s"], input=l.runner.scripts[0][1], text=True, stdout=lab.subprocess.PIPE,
                               stderr=lab.subprocess.STDOUT, env=dict(os.environ, PATH=tools + ":" + os.environ["PATH"]))
        self.assertEqual(p.returncode, 0, p.stdout)
        with open(os.path.join(tools, "qm.log")) as f:
            return work, [json.loads(x) for x in f]

    def test_same_commands_as_ever(self):
        with mock.patch.object(lab.time, "strftime", return_value="T"):
            work, got = self.qm()
        self.assertEqual(got, [
            ["create", "9001", "--name", "lab-T", "--memory", "8192", "--cores", "4", "--cpu", "host", "--ostype", "l26",
             "--net0", "virtio,bridge=vmbr0", "--scsihw", "virtio-scsi-single", "--serial0", "socket", "--vga", "serial0",
             "--agent", "enabled=1", "--tags", "lab-image", "--description", "Built by lab from " + self.OLD["image_url"]],
            ["set", "9001", "--scsi0",
             "tank:0,import-from=%s/noble-server-cloudimg-amd64.img,discard=on,ssd=1" % work],
            ["disk", "resize", "9001", "scsi0", "60G"],
            ["set", "9001", "--boot", "order=scsi0", "--ide2", "tank:cloudinit", "--ciuser", "me", "--ipconfig0",
             "ip=dhcp", "--sshkeys", work + "/keys.pub"],
            ["template", "9001"]])

    def test_own_settings(self):
        create, _, resize, login, _ = self.qm(bridge="vmbr1", vlan=20, vm_cores=2, vm_ram="4G", vm_disk="100G")[1]
        self.assertEqual(create[create.index("--net0") + 1], "virtio,bridge=vmbr1,tag=20")
        self.assertEqual(create[create.index("--cores") + 1], "2")
        self.assertEqual(create[create.index("--memory") + 1], "4096")
        self.assertEqual(resize[-1], "100G")

    def test_disk_option_wins(self):
        l = self.make([], vm_disk="100G")
        self.call(l, "image", "build", "--disk", "30G")
        self.assertIn("DISK=30G\n", l.runner.scripts[0][1])

    def test_local_user_logs_in(self):
        l = self.make([vm(100, "a")])
        l.cfg["vm_user"] = None
        self.call(l, "image", "build")
        self.assertIn("CIUSER=local\n", l.runner.scripts[0][1])
        self.assertEqual(l.user(vm(100, "a")), "local")


class NoDomainTest(ConfigTest):
    def test_the_address_is_used_instead(self):
        l = self.make([vm(100, "a")], domain=None)
        l.keys.add_claude("work", TOKEN)
        l.keys.add_codex("one", AUTH)
        l.keys.add_github("me", GH_TOKEN)
        self.assertEqual(self.call(l, "provision", "a"), 0, self.err.getvalue())
        data = [d for _, _, _, d in l.runner.vm_calls]
        self.assertFalse(any(lab.REGISTER_NAME in d for d in data))
        self.assertNotIn("naming it", self.err.getvalue())
        skill = next(d for d in data if lab.SKILL_INSTALL in d)
        self.assertIn("http://192.0.2.50:3000", skill)
        self.assertNotRegex(skill, r"None|a\.lan")

    def test_nodes_are_not_looked_up_under_a_domain(self):
        asked = []
        for domain in (None, ""):
            r = lab.Runner({"domain": domain})
            r.last_address = {"pve1": "192.0.2.7"}
            with mock.patch.object(lab, "lookup", asked.append), mock.patch.object(
                    lab.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout="hostname pve1\n")):
                self.assertIn("HostName=192.0.2.7", r.route("pve1"))
        self.assertEqual(asked, ["pve1", "pve1"])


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
        return self.call(self.l, "bootstrap", "pve2", "192.0.2.12",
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
        self.assertTrue(pool.startswith("POOL=tank\nNODE=pve2\n"))
        self.assertIn("DISK=/dev/nvme1n1\nSERIAL=S-nvme1n1\n", pool)
        self.assertIn("VMID=9000\n", image)  # although pve1 uses that number too
        self.assertIn("/dev/nvme1n1: 2T KINGSTON", self.out.getvalue())
        with open(self.config) as f:
            self.assertIn("Host pve2\n  HostName 192.0.2.12\n  User root\n", f.read())
        with open(self.known) as f:
            self.assertEqual(f.read(), "192.0.2.12 %s\n" % self.KEY)
        self.assertEqual(os.stat(self.config).st_mode & 0o777, 0o600)

    def test_again_does_only_what_is_missing(self):
        self.info["storages"] += "\ntank"
        self.l.runner.vms.append(vm(9000, "lab-1", node="pve2", template=1, tags="lab-image"))
        self.boot()
        self.assertEqual(self.scripts(), ["REPOS", "UPGRADE"])

    def test_own_pool_name(self):
        self.l.cfg["pool"] = "fast"
        self.boot()
        self.assertIn("POOL=fast\n", self.l.runner.scripts[0][1])
        self.assertIn("make the ZFS pool fast on", self.out.getvalue())
        self.disks.append(self.disk("nvme2n1"))
        with self.assertRaisesRegex(lab.LabError, "for the fast pool"):
            self.boot()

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


# Fake programs, with the exit codes and messages of the real ones. They log what they get.
FAKE_STORE = r"""#!%s
import json, os, shlex, sys
d, tool, argv = os.environ["FAKE"], os.path.basename(sys.argv[0]), sys.argv[1:]
state = open(d + "/state").read() if os.path.exists(d + "/state") else ""
data = sys.stdin.read() if argv[0] in ("-i", "store") else ""
with open(d + "/log", "a") as f:
    f.write(json.dumps([tool] + argv + [data]) + "\n")
items = json.load(open(d + "/items")) if os.path.exists(d + "/items") else {}
def save():
    with open(d + "/items", "w") as f:
        json.dump(items, f)
def end(code, err=""):
    sys.stderr.write(err)
    sys.exit(code)
if tool == "security":
    if state == "locked" and argv[0] != "-i":
        end(36, "security: SecKeychainSearchCopyNext: User interaction is not allowed.\n")
    if state == "locked":
        end(36)
    if argv[0] == "-i":
        w = shlex.split(data)
        items[w[w.index("-s") + 1] + " " + w[w.index("-a") + 1]] = w[w.index("-w") + 1]
        save()
        end(0)
    key = argv[2] + " " + argv[4]
    if key not in items:
        end(44, "security: SecKeychainSearchCopyNext: The specified item could not be found in the keychain.\n")
    if argv[0] == "find-generic-password":
        print(items[key])
    else:
        del items[key]
        save()
else:
    if state == "broken":
        end(1, "secret-tool: Cannot autolaunch D-Bus without X11 $DISPLAY\n")
    key = argv[-3] + " " + argv[-1]
    if argv[0] == "store":
        if state == "locked":
            end(1, "secret-tool: Cannot create an item in a locked collection\n")
        items[key] = data
        save()
    elif argv[0] == "search":
        if key in items:
            print("[/1]\nlabel = x")
            if state == "locked":
                end(0, "secret-tool: Cannot get secret of a locked object\n")
            print("secret = " + items[key])
    elif state == "locked" or key not in items:
        end(1)
    elif argv[0] == "lookup":
        sys.stdout.write(items[key])
    else:
        del items[key]
        save()
""" % sys.executable


class ProgramsTest(ConfigTest):
    """With only our own programs on PATH."""
    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.dir, "bin")
        os.mkdir(self.bin)
        os.environ.update(PATH=self.bin, FAKE=self.dir)

    def program(self, name, text):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, 0o755)

    def state(self, text):
        with open(os.path.join(self.dir, "state"), "w") as f:
            f.write(text)

    def log(self):
        try:
            with open(os.path.join(self.dir, "log")) as f:
                return [json.loads(x) for x in f]
        except FileNotFoundError:
            return []


class StoreTest(ProgramsTest):
    STORES = {"keychain": "security", "secret-tool": "secret-tool", "file": None}

    def keys(self, store):
        if self.STORES.get(store):
            self.program(self.STORES[store], FAKE_STORE)
        return lab.Keys(os.path.join(self.dir, "keys-" + store), store=store)

    def test_values_come_back_exactly(self):
        odd = [b"x" * 2048, bytes(range(1, 256)) * 8, b"\xff\n\n", " a'b\"c $HOME `id` \\ \u00e9\r\n\t".encode(), b"-w", b"%s"]
        for store in self.STORES:
            k = self.keys(store)
            for value in odd:
                with self.subTest(store=store, value=value[:20]):
                    k.set_secret("ONE", value)
                    self.assertEqual(k.secret("ONE"), value)
            k.set_secret("one", b"other")
            self.assertEqual((k.secret("ONE"), k.secret("one")), (odd[-1], b"other"))
            with self.assertRaisesRegex(lab.LabError, "2048"):
                k.set_secret("ONE", b"x" * 2049)
            k.remove_secret("one")
            self.assertEqual((k.secret("ONE"), k.secret("one")), (odd[-1], None))

    def test_logins(self):
        for store in self.STORES:
            with self.subTest(store):
                k = self.keys(store)
                k.add_claude("a.b-c_1", TOKEN)
                k.add_github("me", GH_TOKEN)
                again = lab.Keys(k.root, store=store)
                self.assertEqual((again.claude_token("a.b-c_1"), again.github_token()), (TOKEN, GH_TOKEN))
                k.remove("claude", "a.b-c_1")
                with self.assertRaisesRegex(lab.LabError, "is not in %s; run: lab keys add claude a.b-c_1" % k.store.where):
                    k.claude_token("a.b-c_1")
                k.remove_github()
                self.assertIsNone(k.store.get("lab-github", "vms"))
                k.store.delete("lab-github", "vms")  # nothing there: not an error

    def test_values_stay_out_of_arguments(self):
        for store in ("keychain", "secret-tool"):
            k = self.keys(store)
            k.add_claude("work", TOKEN)
            k.claude_token("work")
            k.remove("claude", "work")
        self.assertGreater(len(self.log()), 6)
        for argv in self.log():
            self.assertNotIn(TOKEN, str(argv[:-1]))

    def test_keychain_commands_never_change(self):
        # Saved items must stay reachable.
        k = self.keys("keychain")
        k.add_claude("work", TOKEN)
        k.set_secret("ONE", b"v")
        k.add_github("me", GH_TOKEN)
        k.claude_token("work")
        k.remove("claude", "work")
        add = lambda service, name, value: [
            ["security", "-i", 'add-generic-password -U -s %s -a "%s" -w "%s"\n' % (service, name, value)],
            ["security", "find-generic-password", "-s", service, "-a", name, "-w", ""]]
        self.assertEqual(self.log(), add("lab-claude", "work", TOKEN) + add("lab-secret", "ONE", "dg==")
                         + add("lab-github", "vms", GH_TOKEN) + [
            ["security", "find-generic-password", "-s", "lab-claude", "-a", "work", "-w", ""],
            ["security", "delete-generic-password", "-s", "lab-claude", "-a", "work", ""]])

    def test_a_failing_store_is_not_a_missing_secret(self):
        for store, state, why in (("keychain", "locked", "not allowed"), ("secret-tool", "locked", "locked"),
                                  ("secret-tool", "broken", "D-Bus")):
            with self.subTest(store=store, state=state):
                self.state("")
                k = self.keys(store)
                k.set_secret("ONE", b"v")
                k.add_claude("work", TOKEN)
                self.assertIsNone(k.secret("NOPE"))
                self.state(state)
                for act in (lambda: k.secret("ONE"), lambda: k.claude_token("work"), lambda: k.remove_secret("ONE"),
                            lambda: k.remove("claude", "work")):
                    with self.assertRaisesRegex(lab.LabError, "could not .*" + why) as e:
                        act()
                    self.assertIn(self.path, str(e.exception))
                with self.assertRaisesRegex(lab.LabError, "could not save"):
                    k.set_secret("TWO", b"v")
                self.assertEqual((k.load()["claude"], list(k.load()["secrets"])), (["work"], ["ONE"]))
                self.state("")
                self.assertEqual(k.secret("ONE"), b"v")

    def test_files_are_private(self):
        k = self.keys("file")
        os.makedirs(k.root, 0o755)
        old = os.umask(0)
        try:
            for value in (b"first", b"second"):
                k.set_secret("ONE", value)
        finally:
            os.umask(old)
        seen = [os.path.join(d, x) for d, dirs, files in os.walk(os.path.join(k.root, "secrets")) for x in files]
        self.assertEqual(len(seen), 1)  # nothing temporary is left
        self.assertEqual(os.stat(seen[0]).st_mode & 0o777, 0o600)
        d = os.path.dirname(seen[0])
        while d != self.dir:
            self.assertEqual(os.stat(d).st_mode & 0o777, 0o700, d)
            d = os.path.dirname(d)
        with mock.patch.object(lab.os, "replace", side_effect=OSError("disk full")), \
                self.assertRaisesRegex(lab.LabError, "disk full"):
            k.set_secret("ONE", b"third")
        self.assertEqual(k.secret("ONE"), b"second")
        self.assertEqual(os.listdir(os.path.dirname(seen[0])), [os.path.basename(seen[0])])
        os.unlink(seen[0])
        os.mkdir(seen[0])  # unreadable, even for root
        for act in (lambda: k.secret("ONE"), lambda: k.remove_secret("ONE")):
            with self.assertRaisesRegex(lab.LabError, "could not"):
                act()

    def test_auto(self):
        for platform, store in (("darwin", lab.Keychain), ("linux", lab.SecretTool)):
            with mock.patch.object(lab.sys, "platform", platform):
                self.assertIs(type(lab.Keys(self.dir).store), store)
                self.assertIs(type(lab.Lab(dict(lab.DEFAULTS)).keys.store), store)
                self.assertIs(type(lab.Lab(dict(lab.DEFAULTS, secret_store="file")).keys.store), lab.Files)

    def test_without_a_keyring_the_person_must_choose(self):
        self.write({"nodes": ["pve1"]})
        stdin = mock.Mock(isatty=lambda: False, buffer=io.BytesIO(b"s3cret"))
        with mock.patch.object(lab.sys, "platform", "linux"), mock.patch.object(lab.sys, "stdin", stdin):
            self.assertEqual(self.main("secrets", "set", "ONE"), 1)
            said = self.err.getvalue()
            for part in ("secret-tool is not installed", "libsecret-tools", '"secret_store": "file"', self.path, "not encrypted"):
                self.assertIn(part, said)
            self.assertEqual(os.listdir(os.path.dirname(self.path)), ["config.json"])
            self.assertEqual(stdin.buffer.tell(), 0)  # said before the person typed anything
            self.write({"nodes": ["pve1"], "secret_store": "file"})
            self.assertEqual(self.main("secrets", "set", "ONE"), 0, self.err.getvalue())
        self.assertEqual(self.out.getvalue(), "saved ONE in lab's unencrypted files\n")

    def test_a_store_that_cannot_work_is_noticed_before_signing_in(self):
        self.program("secret-tool", FAKE_STORE)
        self.state("broken")
        l = lab.Lab(dict(lab.DEFAULTS, secret_store="secret-tool"))
        for add in (l.add_github, lambda: l.add_claude("main")):
            with self.assertRaisesRegex(lab.LabError, "D-Bus"):  # not: gh or claude is not installed
                add()


class MissingProgramsTest(ProgramsTest):
    BOX = NoNodesTest.BOX
    BOX2 = dict(BOX, id="box2-id", name="box2", address="192.0.2.10", host_key="ssh-ed25519 BBBB")

    def real(self, *argv):
        """The whole program with the real runner."""
        self.write({"nodes": ["pve1"], "vm_user": "me", "provision": list(lab.PROVISION)})
        lab.write_private(os.path.join(os.path.dirname(self.path), "machines.json"), json.dumps([self.BOX, self.BOX2]))
        self.out, self.err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.err), \
                mock.patch.object(lab, "lookup", return_value="192.0.2.11"), \
                mock.patch.object(lab.sys, "stdin", mock.Mock(isatty=lambda: True)):
            return lab.main(list(argv))

    def test_each_is_named(self):
        lab.write_private(os.path.join(self.dir, ".ssh", "id_ed25519.pub"), "ssh-ed25519 K me\n")
        for program, *argv in (("ssh", "ls"), ("ssh", "ssh", "box"), ("ssh", "ssh", "pve1"), ("ssh", "run", "box", "--", "x"),
                               ("ssh", "run", "box", "box2", "--", "x"), ("ssh", "agent", "events", "box/1"),
                               ("ssh", "machine", "add", "new", "me@192.0.2.12"), ("ssh", "bootstrap", "pve1"),
                               ("ssh", "cp", "box:a", "box2:b"), ("rsync", "cp", "box:a", self.dir),
                               ("ssh", "provision", "box"), ("codex", "keys", "add", "codex"), ("ssh", "image", "build")):
            with self.subTest(argv):
                if argv[0] == "agent":
                    with mock.patch.object(lab.Lab, "find_agent", return_value=(self.BOX, "1")):
                        rc = self.real(*argv)
                else:
                    rc = self.real(*argv)
                self.assertEqual(rc, 1)
                self.assertIn("%s is not installed on this computer" % program, self.err.getvalue())

    def test_gh_and_go(self):
        with self.assertRaisesRegex(lab.LabError, "^gh is not installed on this computer$"):
            lab.gh(["api", "user"])
        with self.assertRaisesRegex(lab.LabError, "^go is not installed on this computer$"):
            lab.build_sr(self.dir)
        with self.assertRaisesRegex(lab.LabError, "could not build sr from /nowhere"):
            lab.build_sr("/nowhere")

    def test_a_closed_directory_on_path_is_no_traceback(self):
        with mock.patch.object(lab.subprocess, "run", side_effect=PermissionError), \
                self.assertRaisesRegex(lab.NotInstalled, "gh is not"):
            lab.gh([])

    def test_without_git_there_is_no_identity(self):
        l = self.make([vm(100, "a")], provision=[])
        self.assertEqual(self.call(l, "provision", "a"), 0)
        self.assertEqual(self.err.getvalue().count("warning"), 0)
        script = next(d for _, _, _, d in l.runner.vm_calls if "GIT_NAME=" in d)
        self.assertIn("GIT_NAME=''\nGIT_EMAIL=''\n", script)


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
        self.assertEqual(argv[-1], "me@192.0.2.50")

    def test_command_uses_the_shell_setup(self):
        argv = self.argv(self.make([vm(100, "a")]), "claude", "-p", "hi")
        self.assertEqual(argv[-2], "me@192.0.2.50")
        self.assertTrue(argv[-1].endswith("; claude -p hi"))
        self.assertIn("shell.sh", argv[-1])

    def test_falls_back_without_a_key(self):
        l = self.make([vm(100, "a")])
        l.host_key = mock.Mock(side_effect=lab.LabError("no"))
        self.assertEqual(self.argv(l), ["ssh", "me@192.0.2.50"])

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
    def open(self, answer, *argv, viewer=True):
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
        return l, popen.call_args[0][0], run.call_args[0][0] if viewer else None, tunnel

    def test_open(self):
        l, ssh, viewer, tunnel = self.open("/run/user/1000/lab-vnc.sock\n", "a")
        self.assertIn("127.0.0.1:5999:/run/user/1000/lab-vnc.sock", ssh)
        self.assertIn("StrictHostKeyChecking=yes", ssh)
        _, _, command, password = l.runner.vm_calls[0]
        self.assertEqual(viewer, ["open", "vnc://:%s@127.0.0.1:5999" % password.strip()])
        self.assertNotIn(password.strip(), command + str(ssh))
        tunnel.terminate.assert_called_once()

    def test_open_on_linux(self):
        url = "vnc://:pw@127.0.0.1:5999"
        with tempfile.TemporaryDirectory() as d, mock.patch.object(lab.sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {"PATH": d, "DISPLAY": ":0"}):
            self.assertFalse(lab.open_url(url))  # no xdg-open
            for code, opened in ((0, True), (3, False)):
                with open(d + "/xdg-open", "w") as f:
                    f.write('#!/bin/sh\necho noise; echo "$1" > "$0.log"; exit %d\n' % code)
                os.chmod(d + "/xdg-open", 0o755)
                self.assertEqual(lab.open_url(url), opened)
                with open(d + "/xdg-open.log") as f:
                    self.assertEqual(f.read(), url + "\n")
            os.unlink(d + "/xdg-open.log")
            os.environ.update(DISPLAY="", WAYLAND_DISPLAY="")
            self.assertFalse(lab.open_url(url))
            self.assertFalse(os.path.exists(d + "/xdg-open.log"))

    def test_a_viewer_that_keeps_running_has_opened(self):
        viewer = mock.Mock(**{"wait.side_effect": lab.subprocess.TimeoutExpired("xdg-open", 5)})
        with mock.patch.object(lab.sys, "platform", "linux"), mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "w"}), \
                mock.patch.object(lab.subprocess, "Popen", return_value=viewer):
            self.assertTrue(lab.open_url("vnc://x"))
        viewer.kill.assert_not_called()

    def test_without_a_viewer_the_link_is_shown(self):
        with mock.patch.object(lab, "open_url", return_value=False):
            _, _, command, password = self.open("/run/user/1000/lab-vnc.sock\n", "a", viewer=False)[0].runner.vm_calls[0]
        self.assertIn("open this in a VNC viewer: vnc://:%s@127.0.0.1:5999\n" % password.strip(), self.out.getvalue())
        self.assertIn("desktop is open", self.out.getvalue())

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
        with mock.patch.object(self.l, "locate", return_value=("192.0.2.51", "NEW")) as locate:
            self.tab("cp x api:")
            locate.assert_not_called()
            self.assertEqual(self.l.runner.vm_calls[-1][:2], ("192.0.2.50", "ssh-ed25519 HOSTKEY"))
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


class PowerTest(Base):
    """lab shutdown, and lab reboot without a name."""

    def lab(self, stuck=(), no_return=(), refuse=(), answer="yes", tty=True, locked=0):
        l = self.make([])
        self.up = {"pve1": {("qm", 100): "web", ("pct", 200): "dns"}, "pve2": {("qm", 101): "db"}}
        self.off = {"pve1": {("qm", 102): "old"}, "pve2": {}}
        self.boots, self.down, self.sent, self.uid = {"pve1": 1, "pve2": 1}, set(), [], "0"
        self.locked, lock = locked, threading.Lock()

        def run(node, argv, timeout=60, connect_timeout=None):
            with lock:
                return answer_node(node, [str(x) for x in argv] if not isinstance(argv, str) else argv)

        def answer_node(node, argv):
            if node in self.down:
                return 255, "", "no route to host"
            s = argv if isinstance(argv, str) else " ".join(argv)
            if "boot_id" in s:
                return 0, ("%s\n" % self.uid if "id -u" in s else "") + "boot%d\n" % self.boots[node], ""
            if s.startswith("pvesh get /nodes/%s/" % node):
                tool = "qm" if "/qemu" in s else "pct"
                return 0, json.dumps([{"vmid": i, "name": n, "status": state} for state, d in
                                      (("running", self.up), ("stopped", self.off))
                                      for (t, i), n in d[node].items() if t == tool]), ""
            self.sent.append((node, s))
            if argv[1] in ("shutdown", "start"):
                key = argv[0], int(argv[2])
                if argv[1] == "start" and self.locked:
                    self.locked -= 1
                    return 1, "", "cluster not ready - no quorum?"
                if key[1] in stuck:
                    return 255, "", "VM quit/powerdown failed - got timeout"
                a, b = (self.up, self.off) if argv[1] == "shutdown" else (self.off, self.up)
                b[node][key] = a[node].pop(key)
            elif node in refuse:
                return 1, "", "access denied"
            elif s == "systemctl poweroff" or node in no_return:
                self.down.add(node)
            elif s == "systemctl reboot":
                self.boots[node] += 1
                self.off[node].update(self.up[node])
                self.up[node] = {}
            return 0, "", ""

        l.runner.run = run
        self.clock = 0.0

        def sleep(n):
            self.clock += n
        stdin = io.StringIO(answer + "\n")
        stdin.isatty = lambda: tty
        for p in (mock.patch.object(lab.time, "sleep", sleep), mock.patch("sys.stdin", stdin),
                  mock.patch.object(lab.time, "monotonic", lambda: self.clock)):
            p.start()
            self.addCleanup(p.stop)
        return l

    def power(self):
        return sorted(x for x in self.sent if x[1].startswith("systemctl"))

    def test_shutdown_stops_guests_before_nodes(self):
        self.assertEqual(self.call(self.lab(), "shutdown"), 0)
        self.assertEqual(sorted(self.sent[:3]), [("pve1", "pct shutdown 200 --timeout 120"),
                                                 ("pve1", "qm shutdown 100 --timeout 120"),
                                                 ("pve2", "qm shutdown 101 --timeout 120")])
        self.assertEqual(sorted(self.sent[3:]), [("pve1", "systemctl poweroff"), ("pve2", "systemctl poweroff")])
        for word in ("pve1", "pve2", "web (100)", "dns (200)", "db (101)"):
            self.assertIn(word, self.out.getvalue())
        self.assertNotIn("old", self.out.getvalue())

    def test_only_a_full_yes_counts(self):
        for command in ("shutdown", "reboot"):
            for answer in ("y", "", "no", "yes please"):
                with self.subTest(command=command, answer=answer):
                    self.assertEqual(self.call(self.lab(answer=answer), command), 1)
                    self.assertEqual(self.sent, [])
            with self.assertRaisesRegex(lab.LabError, "terminal"):
                self.call(self.lab(tty=False), command)
            self.assertEqual(self.sent, [])

    def test_every_node_must_answer_as_root(self):
        l = self.lab()
        self.down.add("pve2")
        with self.assertRaisesRegex(lab.LabError, "nothing was changed.*pve2"):
            self.call(l, "shutdown")
        self.assertEqual(self.sent, [])
        l = self.lab()
        self.uid = "1000"
        with self.assertRaisesRegex(lab.LabError, "root"):
            self.call(l, "reboot")
        self.assertEqual(self.sent, [])

    def test_a_stuck_guest_keeps_every_node_on(self):
        for command in ("shutdown", "reboot"):
            with self.subTest(command), self.assertRaisesRegex(lab.LabError, r"(?s)no node was.*web \(100\) on pve1.*timeout"):
                self.call(self.lab(stuck=[100]), command)
            self.assertEqual(self.power(), [])

    def test_a_guest_started_meanwhile_keeps_every_node_on(self):
        l = self.lab()
        run = l.runner.run

        def late(node, argv, **kw):
            if argv[:2] == ["qm", "shutdown"]:
                self.up["pve2"][("qm", 103)] = "late"
            return run(node, argv, **kw)
        l.runner.run = late
        with self.assertRaisesRegex(lab.LabError, r"late \(103\)"):
            self.call(l, "shutdown")
        self.assertEqual(self.power(), [])

    def test_a_node_that_refuses_is_reported(self):
        with self.assertRaisesRegex(lab.LabError, "pve2.*access denied"):
            self.call(self.lab(refuse=["pve2"]), "shutdown")
        self.assertEqual(self.down, {"pve1"})

    def test_reboot_brings_back_what_was_running(self):
        l = self.lab(locked=2)
        with mock.patch.object(l, "push_after_boot") as push:
            self.assertEqual(self.call(l, "reboot"), 0)
        self.assertEqual(self.power(), [("pve1", "systemctl reboot"), ("pve2", "systemctl reboot")])
        self.assertEqual(self.up, {"pve1": {("qm", 100): "web", ("pct", 200): "dns"}, "pve2": {("qm", 101): "db"}})
        self.assertEqual(self.off["pve1"], {("qm", 102): "old"})
        self.assertEqual(sorted(c.args[0]["name"] for c in push.call_args_list), ["db", "web"])

    def test_reboot_reports_a_node_that_stays_away(self):
        with self.assertRaisesRegex(lab.LabError, r"(?s)pve2 did not come back.*db \(101\)"):
            self.call(self.lab(no_return=["pve2"]), "reboot")
        self.assertIn(("qm", 100), self.up["pve1"])

    def test_options_need_a_name(self):
        for more in (["--node", "pve1"], ["--force"]):
            with self.assertRaisesRegex(lab.LabError, "name"):
                self.call(self.lab(), "reboot", *more)
            self.assertEqual(self.sent, [])
        with self.assertRaises(lab.LabError):
            self.call(self.lab(), "reboot", "")
        self.assertEqual(self.power(), [])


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

    def test_domain_name_is_one_that_works_here(self):
        for domain, names, want in (("lan", {"pve1.lan": "10.0.0.1"}, "pve1.lan"), ("lan", {}, None), (None, {}, None)):
            with mock.patch.object(lab, "lookup", names.get):
                self.assertEqual(lab.Runner({"domain": domain}).domain_name("pve1"), want)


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
        self.l.scan_host_key = lambda host, port: (self.KEY, [self.KEY])  # this computer trusts it already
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

    def add_typing(self, typed, *argv, user="me", accepts=True):
        """machine add in a terminal, on a machine that lacks the key until ssh-copy-id puts it there."""
        self.ran, self.known = [], None
        self.replies["system=$(uname"] = (255, "", "me@box: Permission denied (publickey,password).")
        self.l.ssh_settings = lambda address: {"hostname": "10.0.0.5", "user": user, "port": "22"}

        def run(argv, **kw):
            self.ran.append((argv, kw))
            path = next(x for x in argv if x.startswith("UserKnownHostsFile=")).partition("=")[2]
            with open(path) as f:
                self.known = f.read()
            if accepts:
                self.replies["system=$(uname"] = self.PROBE
            return types.SimpleNamespace(returncode=0 if accepts else 1)
        stdin = io.StringIO(typed)
        stdin.isatty = lambda: True
        with mock.patch.object(lab, "on_this_computer", run), mock.patch("sys.stdin", stdin), \
                mock.patch.object(lab.getpass, "getuser", return_value="local"):
            return self.call(self.l, "machine", "add", *argv, "--fingerprint", lab.fingerprint(self.KEY))

    def test_add_copies_the_key(self):
        self.assertEqual(self.add_typing("", "box", "me@box.lan", "--port", "2222"), 0)
        (argv, kw), = self.ran
        self.assertEqual((argv[0], argv[-1], kw), ("ssh-copy-id", "me@box.lan", {}))  # its input is the terminal
        self.assertEqual((argv[argv.index("-i") + 1], argv[argv.index("-p") + 1]), (self.pub, "2222"))
        self.assertIn("StrictHostKeyChecking=yes", argv)
        self.assertEqual(self.known, "lab-vm %s\n" % self.KEY)  # the password goes only to the confirmed machine
        self.assertEqual(self.l.machines.get("box")["user"], "me")

    def test_add_asks_for_the_user(self):
        for typed, want in (("admin\n", "admin"), ("\n", "local")):
            self.assertEqual(self.add_typing(typed, "box", user="local"), 0)
            self.assertEqual(self.l.machines.get("box")["user"], want)
            self.assertEqual(self.ran[0][0][-1], want + "@box")
            self.assertEqual(self.sent[-1][4]["user"], want)
            os.unlink(self.l.machines.path)
        with self.assertRaisesRegex(lab.LabError, "user name"):
            self.add_typing("-oProxyCommand=x\n", "box", user="local")
        self.assertEqual(self.ran, [])
        for argv, user in ((["box", "local@box"], "local"), (["box"], "fromconfig")):  # known already
            self.add_typing("", *argv, user=user)
            self.assertNotIn("User on", self.out.getvalue())
            os.unlink(self.l.machines.path)

    def test_add_says_what_to_do_if_the_password_fails(self):
        with self.assertRaisesRegex(lab.LabError, "authorized_keys"):
            self.add_typing("", "box", "me@box", accepts=False)
        self.assertEqual(self.l.machines.all(), [])

    def authorize(self, *argv, nodes=None, login=(0, "", "")):
        """machine authorize, with what each node answers and what the machine's own login there gives."""
        if not self.l.machines.get("box"):
            self.add()
        self.ran, self.sent = [], []
        self.l.known_keys = lambda host, port: [self.KEY]
        self.replies.setdefault("NODE=", "added\n")
        self.replies["BatchMode=yes"] = login
        answers = dict({"pve1": (0, "added\n", ""), "pve2": (0, "added\n", "")}, **(nodes or {}))

        def run(node, argv, **kw):
            self.ran.append((node, argv))
            return answers[node]
        with mock.patch.object(self.l.runner, "run", run):
            return self.call(self.l, "machine", "authorize", *argv)

    def test_authorize_puts_its_key_on_every_node(self):
        self.assertEqual(self.authorize("box", "--yes"), 0)
        self.assertEqual([(n, argv[-2:]) for n, argv in self.ran],
                         [(n, ["ssh-ed25519 BOXKEY", "me@box"]) for n in ("pve1", "pve2")])
        self.assertIn("added the key of box to pve1", self.out.getvalue())
        self.assertIn("on box, use: ssh pve1", self.out.getvalue())
        self.assertEqual(self.l.machines.get("box")["nodes"], ["pve1", "pve2"])

    def test_authorize_one_node(self):
        self.authorize("box", "--node", "pve2", "--yes", nodes={"pve2": (0, "present\n", "")})
        self.assertEqual([n for n, _ in self.ran], ["pve2"])
        self.assertIn("pve2 already has the key of box", self.out.getvalue())

    def test_authorize_asks_first(self):
        with mock.patch("sys.stdin", io.StringIO("y\n")), self.assertRaisesRegex(lab.LabError, "--yes"):
            self.authorize("box")
        self.assertEqual(self.ran, [])
        with mock.patch("sys.stdin", mock.Mock(isatty=lambda: True)), mock.patch("builtins.input", return_value="n"):
            self.assertEqual(self.authorize("box"), 1)
        self.assertEqual(self.ran, [])

    def test_authorize_refuses(self):
        for argv, why in ((["nope", "--yes"], "no machine named"), (["box", "--node", "pve9", "--yes"], "not one of"),
                          (["--yes"], "usage")):
            with self.assertRaisesRegex(lab.LabError, why):
                self.authorize(*argv)
        for key, why in (("", "lab provision box"), ("command=\"x\" ssh-ed25519 K\n", "not an ed25519")):
            self.replies["id_ed25519.pub"] = key
            with self.assertRaisesRegex(lab.LabError, why):
                self.authorize("box", "--yes")
            self.assertEqual(self.ran, [])

    def test_authorize_goes_on_if_a_node_fails(self):
        self.assertEqual(self.authorize("box", "--yes", nodes={"pve1": (255, "", "no route")}), 1)
        self.assertIn("pve1: no route", self.err.getvalue())
        self.assertIn("added the key of box to pve2", self.out.getvalue())
        self.assertEqual(self.l.machines.get("box")["nodes"], ["pve2"])

    def names(self):
        return [data for _, _, _, data, _ in self.sent if "NODE=" in data]

    def test_authorize_teaches_the_machine_the_nodes(self):
        self.authorize("box", "--yes")
        self.assertEqual(len(self.names()), 2)
        for line in ("NODE=pve1\n", "ADDRESS=10.0.0.5\n", "PORT=22\n", "LOGIN=me\n",
                     "HOSTS='pve1,10.0.0.5 %s'\n" % self.KEY):
            self.assertIn(line, self.names()[0])
        self.l.ssh_settings = lambda address: {"hostname": address, "user": "root", "port": "2222"}  # only DNS knows it
        self.authorize("box", "--node", "pve1", "--yes")
        self.assertIn("ADDRESS=192.0.2.11\n", self.names()[0])
        self.assertIn("HOSTS='[pve1]:2222,[192.0.2.11]:2222 %s'\n" % self.KEY, self.names()[0])

    def test_authorize_keeps_the_machines_own_entry(self):
        self.replies["NODE="] = "kept 10.9.9.9\n"
        self.authorize("box", "--node", "pve1", "--yes")
        self.assertIn("keeping its own entry for pve1 (10.9.9.9)", self.err.getvalue())

    def test_authorize_names_script(self):
        """The real script, with an ssh that finds HostName in the config."""
        home, tools = os.path.join(self.dir, "home"), os.path.join(self.dir, "tools")
        os.makedirs(os.path.join(home, ".ssh"))
        os.mkdir(tools)
        with open(os.path.join(tools, "ssh"), "w") as f:
            f.write('#!/bin/sh\nh=$(awk -v n="$3" \'$1=="Host" {on=($2==n)} on && $1=="HostName" {print $2; exit}\' '
                    '~/.ssh/config)\necho "user x"\necho "hostname ${h:-$3}"\n')
        os.chmod(f.name, 0o755)
        config, known = (os.path.join(home, ".ssh", x) for x in ("config", "known_hosts"))
        with open(config, "w") as f:
            f.write("Host pve2\n  HostName 10.9.9.9")
        with open(known, "w") as f:
            f.write("old ssh-ed25519 K")

        def run(node, address="192.0.2.11"):
            script = lab.script_with(lab.MACHINE_NODE_NAME, NODE=node, ADDRESS=address, PORT=22, LOGIN="root",
                                     HOSTS="%s,%s %s" % (node, address, self.KEY))
            return subprocess.run(["bash", "-s"], input=script, env={"HOME": home, "PATH": tools + ":/usr/bin:/bin"},
                                  stdout=subprocess.PIPE, text=True, check=True).stdout
        self.assertEqual([run("pve1"), run("pve1"), run("pve2"), run("pve3", "pve3"), run("pve3", "pve3")],
                         ["added\n", "kept 192.0.2.11\n", "kept 10.9.9.9\n", "added\n", "kept pve3\n"])
        with open(config) as f:
            text = f.read()
        self.assertTrue(text.startswith("Host pve2\n  HostName 10.9.9.9\n"))
        self.assertIn("Host pve1\n  HostName 192.0.2.11\n  Port 22\n  User root\n", text)
        self.assertEqual((text.count("Host pve1"), text.count("Host pve3")), (1, 1))
        with open(known) as f:
            lines = f.read().splitlines()
        self.assertEqual((lines[0], lines.count("pve1,192.0.2.11 " + self.KEY)), ("old ssh-ed25519 K", 1))
        self.assertNotIn("pve2,192.0.2.11 " + self.KEY, lines)  # its own entry, so its own trust

    def provision_with(self, network):
        self.l.runner.domain_name = lambda node: node + ".lan" if node == "pve1" else None
        self.replies["NODES="], self.l.cfg["provision"] = network, []
        self.add()
        self.assertEqual(self.call(self.l, "provision", "box"), 0)
        return self.err.getvalue()

    def test_provision_checks_the_network(self):
        said = self.provision_with("unknown=pve1.lan\nunreachable=pve1\nunreachable=pve2\nroutes=off\n")
        data, = [d for _, _, _, d, _ in self.sent if "NODES=" in d]
        self.assertIn("NODES='pve1 10.0.0.5 22\npve2 10.0.0.5 22'\n", data)
        self.assertIn("NAMES=pve1.lan\n", data)
        self.assertIn("box cannot reach pve1, pve2", said)
        self.assertIn("box cannot look up pve1.lan", said)
        self.assertIn("sudo tailscale set --accept-routes", said)

    def test_provision_is_quiet_about_a_good_network(self):
        self.assertNotIn("warning", self.provision_with("routes=off\n"))

    def test_provision_does_not_blame_tailscale_if_it_takes_routes(self):
        said = self.provision_with("unreachable=pve1\n")
        self.assertIn("cannot reach pve1", said)
        self.assertNotIn("tailscale", said)

    def test_network_script(self):
        tools = os.path.join(self.dir, "tools")
        os.mkdir(tools)
        for name, does in {"timeout": 'shift; exec "$@"', "getent": '[ "$2" = good.lan ]',
                           "tailscale": "echo '  \"RouteAll\": false,'"}.items():
            with open(os.path.join(tools, name), "w") as f:
                f.write("#!/bin/sh\n" + does + "\n")
            os.chmod(f.name, 0o755)
        with socket.socket() as up:
            up.bind(("127.0.0.1", 0))
            up.listen()
            script = lab.script_with(lab.NETWORK_CHECK, NAMES="good.lan bad.lan", NODES="a 127.0.0.1 %d\nb 127.0.0.1 0" % up.getsockname()[1])
            p = subprocess.run(["bash", "-s"], input=script, env={"PATH": tools + ":/usr/bin:/bin"},
                               stdout=subprocess.PIPE, text=True, check=True)
        self.assertEqual(sorted(p.stdout.splitlines()), ["routes=off", "unknown=bad.lan", "unreachable=b"])

    def test_authorize_says_if_the_machine_cannot_log_in(self):
        self.replies["NODES="] = "unreachable=pve1\nroutes=off\n"
        self.assertEqual(self.authorize("box", "--yes", login=(255, "", "ssh: connect: timed out")), 1)
        self.assertIn("box cannot log in to pve1", self.err.getvalue())
        self.assertIn("timed out", self.err.getvalue())
        self.assertEqual(self.err.getvalue().count("--accept-routes"), 1)

    def test_rm_names_the_nodes_that_still_have_its_key(self):
        self.authorize("box", "--yes")
        self.call(self.l, "machine", "rm", "box", "--force")
        self.assertIn("still log in to pve1, pve2", self.err.getvalue())

    def test_authorize_script(self):
        """The real script: it keeps the symlink Proxmox has there, ends an open last line, and adds once."""
        home, real = os.path.join(self.dir, "home"), os.path.join(self.dir, "shared")
        os.makedirs(os.path.join(home, ".ssh"))
        with open(real, "w") as f:
            f.write("#ssh-ed25519 BOXKEY off\nssh-rsa OLD root@pve1")
        link = os.path.join(home, ".ssh", "authorized_keys")
        os.symlink(real, link)
        for want in ("added\n", "present\n"):
            p = subprocess.run(["bash", "-c", lab.NODE_AUTHORIZE, "authorize", "ssh-ed25519 BOXKEY", "me@box"],
                               env=dict(os.environ, HOME=home), stdout=subprocess.PIPE, text=True, check=True)
            self.assertEqual(p.stdout, want)
        self.assertTrue(os.path.islink(link))
        with open(real) as f:
            self.assertEqual(f.read(), "#ssh-ed25519 BOXKEY off\nssh-rsa OLD root@pve1\nssh-ed25519 BOXKEY me@box\n")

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

    def test_names_do_not_reach_the_remote_shell(self):
        """rsync 3.2.4 to 3.2.7 forget to escape a backtick, so the shell would run what is inside."""
        for version, options in (("rsync  version 3.2.7  protocol version 31", ["-s"]),
                                 ("rsync  version 3.4.1  protocol version 32", ["-s"]),
                                 ("rsync  version 3.2.3  protocol version 31", []),  # lab escapes for these
                                 ("openrsync: protocol version 29\nrsync version 2.6.9 compatible", [])):
            with self.subTest(version=version):
                l, calls = self.make([vm(100, "a")]), []

                def run(argv, **kw):
                    calls.append(argv)
                    return types.SimpleNamespace(returncode=0, stdout=version, stderr="")
                with mock.patch.object(lab, "on_this_computer", run):
                    self.call(l, "cp", "a:x`id`", self.dir)
                self.assertEqual(calls[-1][0], "rsync")
                self.assertEqual([x for x in calls[-1] if x == "-s"], options)
                self.assertTrue(calls[-1][-2].endswith(":x`id`" if options else ":x\\`id\\`"), calls[-1])

    def test_copy_goes_through_this_computer_if_needed(self):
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
        self.assertEqual(tab("machine", "authorize", ""), ["box"])
        self.assertEqual(tab("machine", "authorize", "box", "--node", ""), ["pve1", "pve2"])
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
        self.assertIn("me@192.0.2.50", self.run_on(l, all=True)[1])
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

    def test_names_survive_every_rsync(self):
        """With the rsync of this computer (they differ) and a fake ssh that runs the far side here."""
        rsync = shutil.which("rsync")
        if not rsync or lab.subprocess.run([rsync, "--version"], stdout=lab.subprocess.DEVNULL,
                                           stderr=lab.subprocess.DEVNULL).returncode:
            self.skipTest("rsync does not run on this computer")
        names = ["a b.txt", "it's $HOME (1) & \"2\".txt", "back\\slash;x.txt", "#`id`!<é>|.txt"]
        top = os.path.join(self.dir, "cp")
        far, here, tools = (os.path.join(top, x) for x in ("far", "here", "bin"))
        for d in (far, here, tools):
            os.makedirs(d)
        with open(tools + "/ssh", "w") as f:
            f.write("#!/bin/sh\nwhile [ $# -gt 0 ]; do case $1 in -F|-l|-o) shift 2;; -*) shift;; *) break;; esac; done\n"
                    "shift; cd %s && HOME=$PWD exec sh -c \"$*\"\n" % lab.shlex.quote(far))
        os.chmod(tools + "/ssh", 0o755)
        l = self.make([vm(100, "a")])
        with mock.patch.dict(os.environ, {"PATH": tools + ":" + os.environ["PATH"]}):
            def cp(src, dst):
                # --progress writes to the real stdout.
                with mock.patch.object(lab, "on_this_computer", quiet):
                    self.assertEqual(self.call(l, "cp", src, dst), 0)
            real = lab.on_this_computer
            quiet = lambda argv, **kw: real(argv, **kw if "stdout" in kw else dict(kw, stdout=lab.subprocess.DEVNULL))
            for name in names:
                with self.subTest(name=name):
                    with open(os.path.join(here, name), "w") as f:
                        f.write(name)
                    cp(os.path.join(here, name), "a:~/new dir/")
                    cp("a:new dir/" + name, os.path.join(top, "back", ""))
                    with open(os.path.join(top, "back", name)) as f:
                        self.assertEqual(f.read(), name)
                    cp(os.path.join(here, name), "a:" + name)
                    self.assertTrue(os.path.exists(os.path.join(far, name)))
            with self.subTest(name="wildcard"):
                cp("a:new dir/*.txt", os.path.join(top, "all", ""))
                self.assertEqual(sorted(os.listdir(os.path.join(top, "all"))), sorted(names))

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
            self.assertEqual((ip, key), ("192.0.2.50", "ssh-ed25519 HOSTKEY"))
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


class PartsTest(Base):
    """What "provision" in the config turns on, and that the rest leaves no trace."""
    CASES = ([], ["github"], ["claude"], ["codex"], ["github", "claude", "codex"])

    def ready(self, parts, logins=True, **kw):
        l = self.make([vm(100, "a", **kw)], provision=parts)
        if logins:
            l.keys.add_claude("work", TOKEN)
            l.keys.add_codex("one", AUTH)
            l.keys.add_github("me", GH_TOKEN)
        return l

    def box(self, l):
        l.machines.save({"id": "b0", "name": "box", "type": "machine", "address": "192.0.2.60", "user": "me",
                         "port": 22, "host_key": "ssh-ed25519 BOX", "tags": "", "note": "", "added": []})
        real = l.runner.vm

        def remote(ip, key, command, data=b"", **kw):
            command = lab.shlex.split(command)[2] if command.startswith("bash -c ") else command
            out = real(ip, key, command, data, **kw)
            return (0, "[]", "") if "sr status" in command else out
        l.runner.vm = remote

    def sent(self, l):
        """The names of the things a VM was sent."""
        marks = {"setup": ("ssh-keygen", ), "sr": ("SHA256SUMS",), "gh key": ("cat ~/.ssh/id_ed25519.pub",),
                 "gh login": ("gh auth login",), "claude": ("sr login claude",), "codex": (".auth.new",),
                 "skill": (lab.SKILL_INSTALL.splitlines()[1] + "\numask 022\nfor d",), "tidy": (lab.SR_TIDY,)}
        text = [c + "\n" + d for _, _, c, d in l.runner.vm_calls]
        return [k for k, m in marks.items() if any(x in t for t in text for x in m)]

    WANT = {"": ["setup"], "github": ["setup", "gh key", "gh login"], "claude": ["setup", "sr", "claude", "skill", "tidy"],
            "codex": ["setup", "sr", "codex", "skill"],
            "github,claude,codex": ["setup", "sr", "gh key", "gh login", "claude", "codex", "skill", "tidy"]}

    def test_each_part_sends_only_its_own(self):
        for name in ("a", "box"):
            for parts in self.CASES:
                with self.subTest(name=name, parts=parts):
                    self.setUp()
                    l = self.ready(parts)
                    self.box(l)
                    self.assertEqual(self.call(l, "provision", name), 0, self.err.getvalue())
                    self.assertEqual(self.sent(l), self.WANT[",".join(parts)])
                    self.assertNotIn("warning", self.err.getvalue())
                    self.assertIn(name + " is ready", self.out.getvalue())
                    self.assertEqual([a[:2] for a, _ in self.gh_calls], [
                        ["api", "meta"], ["api", "--paginate"], ["api", "user/keys"]] if "github" in parts else [])
                    self.assertEqual(bool(self.gh_keys), "github" in parts)
                    self.assertEqual(bool(l.keys.codex_lease("pve1/100" if name == "a" else "machine/b0")),
                                     "codex" in parts)
                    text = "\n".join(c + d for _, _, c, d in l.runner.vm_calls)
                    for part, secret in (("github", GH_TOKEN), ("claude", TOKEN), ("codex", "r1")):
                        self.assertEqual(secret in text, part in parts, part)
                    self.assertNotIn("#:", text)

    def test_a_part_without_a_login_is_incomplete(self):
        for part, label in (("github", "signing in gh"), ("claude", "adding Claude logins"),
                            ("codex", "adding a Codex login")):
            l = self.ready([part], logins=False)
            self.assertEqual(self.call(l, "provision", "a"), 1)
            self.assertIn("incomplete: %s." % label, self.err.getvalue())
        l = self.ready([], logins=False)
        self.assertEqual(self.call(l, "provision", "a"), 0)

    def test_new_user_gets_a_vm_without_any_login(self):
        l = self.make([vm(9000, "t", template=1)], provision=[], default_node="pve1")
        self.assertEqual(self.call(l, "new", "b"), 0, self.err.getvalue())
        self.assertEqual(self.sent(l), ["setup"])
        self.assertEqual((self.gh_calls, self.chain.argv), ([], []))

    def test_tools_do_not_need_a_github_login(self):
        l = self.ready(["github"])
        l.gh = mock.Mock(side_effect=lab.LabError("gh is not signed in"))
        self.assertEqual(self.call(l, "provision", "a"), 1)
        self.assertIn("setup", self.sent(l))
        self.assertIn("incomplete: installing tools, adding the GitHub key.", self.err.getvalue())

    def test_setup_scripts_do_only_their_parts(self):
        tools = os.path.join(self.dir, "tools")
        os.mkdir(tools)
        for name, does in {"sudo": "", "getent": "exit 1", "timeout": 'shift; exec "$@"', "ssh-keygen": "", "fish": "",
                           "git": "", "curl": """
while [ "$1" != -o ]; do case $1 in https*) url=$1;; esac; shift; done
case $url in *claude*) c=claude;; *) c=codex;; esac
printf 'printf "#!/bin/sh\\\\n" > ~/.local/bin/%s; chmod 755 ~/.local/bin/%s\\n' $c $c > "$2"
"""}.items():
            with open(os.path.join(tools, name), "w") as f:
                f.write("#!/bin/sh\n" + does + "\n")
            os.chmod(f.name, 0o755)
        for name in ("a", "box"):
            for parts in self.CASES:
                with self.subTest(name=name, parts=parts):
                    self.setUp()
                    l = self.ready(parts)
                    self.box(l)
                    self.call(l, "provision", name)
                    home = os.path.join(self.dir, "home")
                    os.mkdir(home)
                    env = {"HOME": home, "PATH": tools + ":/usr/bin:/bin", "SHELL": "/bin/sh"}
                    script = next(d for _, _, _, d in l.runner.vm_calls if "ssh-keygen" in d)
                    p = lab.subprocess.run(["bash"], input=script, text=True, env=env, capture_output=True)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    there = lambda path: os.path.exists(os.path.join(home, path))
                    for part in ("claude", "codex"):
                        self.assertEqual(there(".local/bin/" + part), part in parts)
                    self.assertEqual(there(".codex"), "codex" in parts)
                    self.assertEqual(there(".claude.json"), "claude" in parts)
                    with open(os.path.join(home, ".ssh/known_hosts")) as f:
                        self.assertEqual(f.read(), "github.com ssh-ed25519 GITHUB\n" if "github" in parts else "")
                    shells = [".config/lab/shell.sh"] + [".config/fish/conf.d/lab.fish"] * (name == "box")
                    for shell in shells:
                        with open(os.path.join(home, shell)) as f:
                            text = f.read()
                        for part in ("claude", "codex"):
                            self.assertEqual("sr %s " % part in text, part in parts, shell)
                        self.assertIn(".local/bin", text)
                        self.assertEqual("sr" in lab.re.findall(r"\w+", text), bool({"claude", "codex"} & set(parts)))
                    p = lab.subprocess.run(["sh", "-eu", os.path.join(home, shells[0])], env=env, capture_output=True)
                    self.assertEqual((p.returncode, p.stderr), (0, b""))

    def test_every_script_parses(self):
        for parts in self.CASES:
            for s in (lab.SETUP_SCRIPT, lab.MACHINE_SETUP, lab.MACHINE_CHECK, lab.SHELL_SETUP, lab.MACHINE_SHELL):
                for shell in ("bash", "sh"):
                    p = lab.subprocess.run([shell, "-n"], input=lab.for_parts(s, parts), text=True)
                    self.assertEqual(p.returncode, 0)

    def test_machine_needs_gh_only_for_github(self):
        for parts in self.CASES:
            p = lab.subprocess.run(["/bin/bash"], input=lab.for_parts(lab.MACHINE_CHECK, parts), text=True,
                                   env={"HOME": self.dir, "PATH": "/nowhere"}, capture_output=True)
            missing = p.stdout.splitlines()[0]
            self.assertEqual(missing, "missing=curl tar git gh rsync" if "github" in parts else
                             "missing=curl tar git rsync")

    def test_skill_goes_only_to_agents_that_are_on(self):
        for parts, dirs in ((["claude"], [".claude"]), (["codex"], [".codex"]),
                            (["claude", "codex"], [".claude", ".codex"])):
            self.setUp()
            l = self.ready(parts)
            self.call(l, "provision", "a")
            script = next(d for _, _, _, d in l.runner.vm_calls if "for d in ~/.c" in d)
            lab.subprocess.run(["bash"], input=script, text=True, env={"HOME": self.dir, "PATH": "/usr/bin:/bin"})
            self.assertEqual([d for d in (".claude", ".codex") if os.path.exists(os.path.join(self.dir, d))], dirs)

    def test_skill_claims_no_tailnet_it_did_not_see(self):
        box = {"type": "machine", "name": "box"}
        for text in (lab.skill_text(vm(100, "a"), "a.lan"), lab.skill_text(box, "192.0.2.60")):
            self.assertNotIn("tailnet", text)
            self.assertNotIn("@", lab.re.sub(r"\S+@\S+\.\w+", "", text))
        self.assertIn("on the tailnet itself", lab.skill_text(box, "box.x.ts.net", tailnet=True))

    def test_skill_warns_about_the_vpn_everywhere(self):
        box = {"type": "machine", "name": "box"}
        for text in (lab.skill_text(vm(100, "a"), "a.lan"), lab.skill_text(box, "192.0.2.60"),
                     lab.skill_text(box, "box.x.ts.net", tailnet=True)):
            self.assertIn("on another device, on the home network, or a VPN into it, so", text)
            self.assertIn("Anyone on the home network, or a VPN into it, can open", text)

    def test_router_that_does_not_know_the_name(self):
        l = self.ready(["claude"])
        real = l.runner.vm
        l.runner.vm = lambda ip, key, command, data=b"", **kw: (1, "", "long\nstory") if lab.REGISTER_NAME.encode() in data \
            else real(ip, key, command, data, **kw)
        self.assertEqual(self.call(l, "provision", "a"), 0)
        said = [x for x in self.err.getvalue().splitlines() if "the router" in x]
        self.assertEqual(said, ["a: could not confirm that the router knows a.lan; use the address 192.0.2.50 instead"])
        self.assertNotIn("incomplete", self.err.getvalue())
        self.assertNotIn("story", self.err.getvalue())
        self.assertEqual(self.out.getvalue(), "a is ready at 192.0.2.50: lab ssh a\n")
        skill = next(d for _, _, _, d in l.runner.vm_calls if lab.SKILL_MARK in d)
        self.assertIn("http://192.0.2.50:3000", skill)
        self.assertNotIn("a.lan", skill)

    def test_ready_message(self):
        l = self.ready([])
        self.call(l, "provision", "a")
        self.assertEqual(self.out.getvalue(), "a is ready: lab ssh a\n")

    def test_options_for_a_part_that_is_off(self):
        l = self.ready(["github", "claude"])
        for argv in (("provision", "a", "--codex", "own"), ("new", "b", "--codex", "shared")):
            with self.assertRaisesRegex(lab.LabError, "lab init --provision github,claude,codex"):
                self.call(l, *argv)
        l.cfg["provision"] = []
        with self.assertRaisesRegex(lab.LabError, "sr is only for"):
            self.call(l, "provision", "a", "--sr-from", "/src")
        self.assertEqual((l.runner.calls, l.runner.vm_calls), ([], []))

    def test_turning_an_agent_off_keeps_its_shell_function(self):
        l = self.ready(["claude"])
        old = lab.for_parts(lab.SHELL_SETUP, ["codex"])
        real = l.runner.vm
        l.runner.vm = lambda ip, key, command, data=b"", **kw: (
            real(ip, key, command, data, **kw) and 0, old, "") if command.startswith("cat ~/.config/lab/shell.sh") \
            else real(ip, key, command, data, **kw)
        self.call(l, "provision", "a")
        script = next(d for _, _, _, d in l.runner.vm_calls if "ssh-keygen" in d)
        self.assertIn('sr claude "$@"', script)
        self.assertIn('sr codex "$@"', script)
        self.assertNotIn("codex/install.sh", script)
        self.call(l, "desktop", "setup", "a")  # writes what is there, not what is on
        self.assertIn('sr codex "$@"', l.runner.vm_calls[-1][3])
        self.assertNotIn('sr claude "$@"', l.runner.vm_calls[-1][3])

    def test_upgrade(self):
        l = self.ready([], tags="lab-managed")
        self.assertEqual(self.call(l, "upgrade", "--all"), 0)
        self.assertIn("nothing to upgrade", self.out.getvalue())
        self.assertNotIn("sr", self.sent(l))
        l.runner.vm_calls.clear()
        real = l.runner.vm
        l.runner.vm = lambda ip, key, command, data=b"", **kw: (0, "/x/sr\n", "") if "command -v sr" in command \
            else real(ip, key, command, data, **kw)
        self.call(l, "upgrade", "a")  # set up earlier
        self.assertIn("sr", self.sent(l))
        self.assertTrue(l.runner.vm_calls[-1][2].endswith("sr upgrade"))

    def test_rm_without_github_never_calls_gh(self):
        l = self.ready([], logins=False, tags="lab-managed")
        self.box(l)
        self.call(l, "provision", "a")
        self.call(l, "provision", "box")
        self.call(l, "rm", "a", "--force")
        self.assertNotIn("warning", self.err.getvalue())
        self.call(l, "machine", "rm", "box", "--force")
        self.assertNotIn("warning", self.err.getvalue())
        self.assertEqual(self.gh_calls, [])

    def test_rm_cleans_up_a_part_that_is_off_now(self):
        l = self.make([vm(100, "a", tags="lab-managed")])  # no saved GitHub login, only this computer's gh
        l.keys.add_claude("work", TOKEN)
        l.keys.add_codex("one", AUTH)
        self.box(l)
        for name, argv in (("a", ("rm",)), ("box", ("machine", "rm"))):
            l.cfg["provision"] = list(lab.PROVISION)
            self.call(l, "provision", name)
            self.assertEqual(len(self.gh_keys), 1)
            l.cfg["provision"] = []
            self.call(l, *argv, name, "--force")
            self.assertEqual((self.gh_keys, l.keys.load()["codex"], l.keys.load()["github_keys"]), ([], {"one": None}, []))
        self.assertTrue(any("sr remove claude work" in c for _, _, c, _ in l.runner.vm_calls))

    def test_rm_of_a_vm_set_up_before_lab_took_notes(self):
        for parts, login, tags, want in ((["github"], False, "lab-managed", True), ([], True, "lab-managed", True),
                                         ([], False, "lab-managed", False), (["github"], True, "", False)):
            self.setUp()
            l = self.ready(parts, logins=False, tags=tags)
            if login:
                l.keys.add_github("me", GH_TOKEN)
            self.gh_keys.append({"id": 7, "title": "lab/pve1/100/a", "key": "k"})
            self.call(l, "rm", "a", "--force")
            self.assertEqual(self.gh_keys == [], want, (parts, login, tags))

    def test_agent_start_says_how_to_get_the_agent(self):
        l = self.ready(["codex"])
        seen = []
        l.agent_run = lambda v, script, what="", **env: seen.append((script, env)) or "/home/me\n"
        for cmd in (None, ["claude"]):
            a = lab.build_parser().parse_args(["agent", "start", "a", "hi"])
            a.cmd = cmd
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                l.cmd_agent(a)
        self.assertEqual([e["AGENT"] for _, e in seen], ["codex", "claude"])  # the default is one that is on
        said = []
        for script, env in seen:
            p = lab.subprocess.run(["/bin/bash"], input=lab.script_with(script, **env), text=True, capture_output=True,
                                   env={"HOME": self.dir, "PATH": "/nowhere"})
            self.assertEqual(p.returncode, 1)
            said.append(p.stderr)
        self.assertEqual(said, ["sr is not installed here; run: lab provision a\n",
                                "sr is not installed here; run: lab provision a, after: lab init --provision claude,codex\n"])


class PartKeysTest(Base):
    def setup_keys(self, l, answers=()):
        added, asked = [], []
        l.add_claude = added.append
        l.add_github = lambda: added.append("github")
        l.add_codex = lambda name=None: added.append("codex")
        with mock.patch("builtins.input", lambda q: asked.append(q) or "y"):
            self.call(l, "keys", "setup")
        return added

    def test_offers_only_what_is_on(self):
        for parts, want in ((["github"], ["github"]), (["claude"], ["main"]), (["codex"], ["codex"])):
            l = self.make([], provision=parts)
            l.sr_accounts = lambda p: ["default"]
            self.assertEqual(self.setup_keys(l), want)

    def test_nothing_on(self):
        with self.assertRaisesRegex(lab.LabError, "lab init --provision"):
            self.setup_keys(self.make([], provision=[]))

    def test_without_sr_here(self):
        with mock.patch.object(lab.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(self.setup_keys(self.make([])), ["github", "main", "codex"])
            l = self.make([], provision=["claude"])
            with self.assertRaisesRegex(lab.LabError, "claude is not installed on this computer"):
                self.call(l, "keys", "add", "claude", "main")
        broken = types.SimpleNamespace(returncode=1, stdout="oops")
        with mock.patch.object(lab.subprocess, "run", return_value=broken), self.assertRaisesRegex(lab.LabError, "sr status"):
            self.setup_keys(self.make([]))

    def test_sr_without_accounts(self):
        l = self.make([])
        l.sr_accounts = lambda p: []
        self.assertEqual(self.setup_keys(l), ["github", "main", "codex"])
        l.keys.add_claude("work", TOKEN)
        self.assertEqual(self.setup_keys(l), ["github", "codex"])
        self.assertIn("claude/work: already set up", self.out.getvalue())

    def test_no_keys(self):
        self.call(self.make([]), "keys")
        self.assertIn("run: lab keys setup", self.out.getvalue())
        self.call(self.make([], provision=[]), "keys")
        self.assertIn("lab init --provision github,claude,codex", self.out.getvalue())

    def test_logins_that_are_off_are_shown_as_unused(self):
        l = self.make([], provision=["claude"])
        l.keys.add_claude("work", TOKEN)
        l.keys.add_github("me", GH_TOKEN)
        self.call(l, "keys")
        self.assertRegex(self.out.getvalue(), r"github +me +no new VMs \(off\)")
        self.assertRegex(self.out.getvalue(), r"claude +work +every VM")
        l.add_codex = lambda name=None: None
        self.call(l, "keys", "add", "codex")
        self.assertIn("lab init --provision claude,codex", self.err.getvalue())



class LogTest(Base):
    """What lab leaves in its log file, run the way a person runs it."""

    def setUp(self):
        super().setUp()
        self.path = os.path.join(self.dir, "state", "lab", "lab.log")
        self.config = os.path.join(self.dir, "config.json")
        self.settings()
        self.runner = FakeRunner([vm(100, "web")])
        for p in (mock.patch.dict(os.environ, XDG_STATE_HOME=os.path.join(self.dir, "state"), LAB_CONFIG=self.config,
                                  XDG_CACHE_HOME=os.path.join(self.dir, "cache")),
                  mock.patch.object(lab, "Runner", lambda cfg, verbose=False: self.runner),
                  mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO()))):
            p.start()
            self.addCleanup(p.stop)

    def settings(self, **more):
        with open(self.config, "w") as f:
            json.dump(dict({"nodes": ["pve1"], "vm_user": "me"}, **more), f)

    def main(self, *argv):
        self.out, self.err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.err):
            return lab.main(list(argv))

    def log(self):
        try:
            with open(self.path) as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def test_a_command_leaves_its_start_and_end(self):
        self.assertEqual(self.main("stop", "web", "--force"), 0)
        first, last = self.log().splitlines()[0], self.log().splitlines()[-1]
        self.assertRegex(first, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} \[\d+\] INFO lab [\d.]+: stop target=web force$")
        self.assertRegex(last, r"INFO stop: exit 0 after \d+\.\ds$")
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(self.path)).st_mode & 0o777, 0o700)

    def test_errors_and_warnings(self):
        self.settings(colour=1)
        self.assertEqual(self.main("info", "nosuch"), 1)
        self.assertRegex(self.log(), r"WARNING config \S+: unknown key 'colour'")
        self.assertRegex(self.log(), r"ERROR no VM with name 'nosuch'")
        self.assertIn("info: exit 1", self.log())
        self.assertIn("lab: no VM with name 'nosuch'", self.err.getvalue())  # and still on the screen

    def test_a_wrong_config_is_logged(self):
        self.settings(vm_cores="many")
        self.assertEqual(self.main("ls"), 1)
        self.assertRegex(self.log(), r'ERROR config \S+: "vm_cores" must be')

    def test_a_crash_leaves_its_traceback(self):
        with mock.patch.object(lab.Lab, "cmd_ls", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.main("ls")
        self.assertIn("RuntimeError: boom", self.log())
        self.assertIn("Traceback", self.log())
        for line in self.log().splitlines():
            self.assertRegex(line, r"^\d{4}-")  # one entry stays one line

    def test_private_text_stays_out(self):
        prompt = "fix the login page of project-tulip"
        self.main("note", "web", "door code 4711")
        self.main("agent", "start", prompt)            # the target is missing, so the prompt is in its place
        self.main("run", "web", "--", "deploy", "--password=hunter22")
        self.main("ssh", "nosuch", "--", "export KEY=swordfish")
        self.main("secrets", "set", "swordfish-value")  # the value in place of the name
        self.main("secrets", "grant", "web", "swordfish-value")
        self.main("keys", "rm", "claude", "sk-ant-oat01-abcdefgh")
        for text in ("4711", "tulip", "hunter22", "swordfish", "abcdefgh"):
            self.assertNotIn(text, self.log())
        for name in ("note target=web", "agent action=start", "secrets action=grant", "keys action=rm provider=claude"):
            self.assertIn(": " + name, self.log())

    def test_tokens_in_messages_are_masked(self):
        lab.LOG.open("info")
        self.addCleanup(lab.LOG.close)
        for token in ("sk-ant-oat01-Ab_c-9", "gho_abcDEF123456", "github_pat_11AB_cd", "ghp_abcDEF123456",
                      "eyJhbGciOi.eyJzdWIi.c2lnbmF0", "sk-proj-abcdef123456"):
            lab.LOG.error("failed with %s here" % token)
            self.assertNotIn(token, self.log())
        self.assertIn("failed with *** here", self.log())

    def test_text_from_elsewhere_cannot_forge_a_line(self):
        lab.LOG.open("info")
        self.addCleanup(lab.LOG.close)
        lab.LOG.error("bad\n2026-01-01T00:00:00+0000 [1] INFO fake\x1b[31m" + "x" * 9000)
        self.assertEqual(len(self.log().splitlines()), 1)
        self.assertNotIn("\x1b", self.log())
        self.assertLess(len(self.log()), 5000)

    def test_steps_of_provisioning(self):
        lab.LOG.open("info")
        self.addCleanup(lab.LOG.close)

        def fail():
            raise lab.LabError("no route")
        with contextlib.redirect_stderr(io.StringIO()):
            step = lab.Lab(lab.load_config(), runner=self.runner).stepper("web", [])
            step("installing tools", fail)
        self.assertRegex(self.log(), r"INFO web: installing tools\n.*WARNING no route\n$")

    def test_asking_a_node_leaves_lab_s_own_stdin_alone(self):
        # "echo hi | lab ssh web -- cat": the ssh to the node must not swallow what is meant for the VM.
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "ssh"), "w") as f:
                f.write("#!/bin/sh\ncat\n")
            os.chmod(os.path.join(d, "ssh"), 0o755)
            code = ("import importlib.machinery as m, sys; lab = m.SourceFileLoader('lab', %r).load_module();"
                    "r = lab.Runner(dict(lab.DEFAULTS, nodes=['pve1'])); got = r.run('pve1', ['true'])[1];"
                    "sys.stdout.write(repr((got, sys.stdin.read())))" % os.path.join(HERE, "lab"))
            p = lab.subprocess.run([sys.executable, "-W", "ignore", "-c", code], input="for the VM", text=True, capture_output=True,
                                   env=dict(os.environ, PATH=d + os.pathsep + os.environ["PATH"], HOME=d))
        self.assertEqual(p.stdout, repr(("", "for the VM")), p.stderr)

    def test_ssh_calls(self):
        calls = [("info", 255, True), ("info", 1, False), ("debug", 1, True), ("debug", 0, True)]
        for level, rc, logged in calls:
            with self.subTest(level=level, rc=rc):
                lab.LOG.open(level)
                self.addCleanup(lab.LOG.close)
                before = len(self.log())
                done = types.SimpleNamespace(returncode=rc, stdout="", stderr="Connection refused")
                runner = RealRunner({"vm_user": "me", "ssh_user": None})
                runner._routes["pve1"] = []
                with mock.patch.object(lab.subprocess, "run", return_value=done):
                    runner.run("pve1", ["qm", "set", "100", "--description", "door code 4711"])
                new = self.log()[before:]
                self.assertEqual(bool(new), logged)
                self.assertNotIn("4711", new)
                if logged:
                    self.assertRegex(new, r"ssh pve1: qm set: exit %d after" % rc)
                if rc == 255:
                    self.assertRegex(new, "WARNING .*Connection refused")

    def test_a_guest_agent_that_is_not_up_yet_is_no_failed_connection(self):
        """Proxmox's qm also exits with 255, and a VM that boots has no agent for a while."""
        runner = RealRunner({"vm_user": "me", "ssh_user": None})
        runner._routes["pve1"] = []
        agent = ["qm", "guest", "cmd", "100", "network-get-interfaces"]
        for argv, err, logged in (
                (agent, "QEMU guest agent is not running\n", False),
                (agent, "VM 100 is not running\n", False),
                (agent, "ssh: connect to host pve1 port 22: Connection refused\n", True),
                (agent, "Connection closed by 192.0.2.11 port 22\n", True),
                (["qm", "set", "100"], "VM 100 is not running\n", True)):
            with self.subTest(argv=argv, err=err):
                lab.LOG.open("info")
                self.addCleanup(lab.LOG.close)
                before = len(self.log())
                done = types.SimpleNamespace(returncode=255, stdout="", stderr=err)
                with mock.patch.object(lab.subprocess, "run", return_value=done):
                    self.assertEqual(runner.run("pve1", argv), (255, "", err))
                self.assertEqual("WARNING" in self.log()[before:], logged)

    def test_off_and_levels(self):
        self.settings(log="off")
        self.main("ls")
        self.assertFalse(os.path.exists(self.path))
        self.settings(log="loud")
        self.assertEqual(self.main("ls"), 1)
        self.assertIn('"log" must be one of: info, debug, off', self.err.getvalue())

    def test_completion_does_not_log(self):
        self.main("__complete", "fish", "info", "")
        self.assertEqual(self.log(), "")

    def test_a_log_that_cannot_be_written_changes_nothing(self):
        with open(os.path.join(self.dir, "state"), "w"):  # a file where the directory should be
            pass
        self.assertEqual(self.main("ls"), 0)
        self.assertEqual(self.err.getvalue(), "")
        self.assertIn("web", self.out.getvalue())

    def test_a_long_log_is_rotated_once(self):
        os.makedirs(os.path.dirname(self.path))
        for text in ("first", "second"):
            with open(self.path, "w") as f:
                f.write(text + "\n" + "x" * lab.LOG_MAX)
            self.main("ls")
            self.assertLess(len(self.log()), 5000)
            with open(self.path + ".1") as f:
                self.assertTrue(f.read().startswith(text))
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.path))), ["lab.log", "lab.log.1"])

    def test_handing_over_to_ssh_is_logged(self):
        with mock.patch.object(lab.os, "execvp", side_effect=SystemExit(0)), self.assertRaises(SystemExit):
            self.main("ssh", "pve1")
        self.assertIn("INFO continues as ssh", self.log())


class SnapTest(Base):
    def rollback(self, status):
        runner = FakeRunner([vm(100, "web")])
        run = runner.run

        def answer(node, argv, **kw):
            rc = run(node, argv, **kw)
            return status if list(argv) == ["qm", "status", "100"] else rc
        runner.run = answer
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(lab.main(["--nodes", "pve1", "snap", "web", "rollback", "before"], runner=runner), 0)
        self.assertIn(("pve1", ["qm", "rollback", "100", "before"]), runner.calls)
        return out.getvalue()

    def test_a_rollback_that_leaves_the_vm_off_says_so(self):
        self.assertEqual(self.rollback((0, "status: stopped\n", "")),
                         "web rolled back to 'before'\nit is off now; start it with: lab start web\n")

    def test_a_rollback_that_leaves_it_running_or_unknown_does_not(self):
        for status in ((0, "status: running\n", ""), (255, "", "no route")):
            self.assertEqual(self.rollback(status), "web rolled back to 'before'\n")


class HelpTest(ConfigTest):
    def setUp(self):
        super().setUp()
        self.parser = lab.build_parser()
        self.sub = next(x for x in self.parser._actions if isinstance(x, lab.argparse._SubParsersAction))

    def show(self, *argv):
        out = io.StringIO()
        with mock.patch.dict(os.environ, COLUMNS="80"), contextlib.redirect_stdout(out):
            self.assertEqual(lab.main(list(argv)), 0)
        return out.getvalue()

    def parses(self, line):
        words = lab.shlex.split(line, comments=True)
        self.assertEqual(words.pop(0), "lab", line)
        i = lab.find_subcommand(words)
        if i is not None and words[i] in ("ssh", "run", "agent") and "--" in words:
            words = words[:words.index("--")]
        try:
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                _, unknown = self.parser.parse_known_args(words)
        except SystemExit:
            self.fail("does not parse: " + line)
        self.assertTrue(not unknown or words[i] == "tag", line)

    def test_every_command_is_in_one_group_of_the_help(self):
        listed = [c for _, commands in lab.COMMAND_GROUPS for c in commands]
        self.assertEqual(sorted(listed), sorted(self.sub.choices))
        text = self.show("--help")
        for c in listed:
            self.assertRegex(text, r"(?m)^  %s +\S" % c)
        for part in ("lab init", "lab --cli", "lab <command> --help", "--verbose", "https://github.com/"):
            self.assertIn(part, text)
        self.assertEqual(self.show(), text)  # also without arguments

    def test_help_fits_a_terminal(self):
        for argv in [["--help"]] + [[c, "--help"] for c in self.sub.choices]:
            for line in self.show(*argv).splitlines():
                self.assertLessEqual(len(line), 80, (argv, line))

    def test_each_command_explains_itself(self):
        for name, sp in self.sub.choices.items():
            with self.subTest(command=name):
                self.assertTrue(sp.description)
                self.assertEqual([x.dest for x in sp._actions if not x.help], [])
                examples = [x for x in sp.format_help().partition("examples:\n")[2].splitlines() if x.strip()]
                self.assertTrue(examples)
                for line in examples:
                    self.assertEqual(lab.shlex.split(line, comments=True)[:2], ["lab", name])
                    self.parses(line)

    def test_guide_for_agents(self):
        text = self.show("--cli")
        blocks = lab.re.findall(r"```bash\n(.*?)```", text, lab.re.S)
        lines = [x for b in blocks for x in map(str.strip, b.splitlines()) if x.startswith("lab ")]
        self.assertGreater(len(lines), 20)
        for line in lines:
            self.parses(line)
        for c in self.sub.choices:
            self.assertRegex(text, r"(?m)^  %s +\S" % c)
        self.assertNotRegex(text, r"pve\d")
        self.assertIn("never ask", text)
        self.assertLess(len(text), 14000)  # it goes into an agent's context

    def test_key_setup_without_a_terminal_says_so(self):
        self.write({"nodes": ["alpha"], "provision": ["claude"], "secret_store": "file"})
        err = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO()), contextlib.redirect_stderr(err), \
                contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(lab.Lab, "sr_accounts", return_value=[]):
            self.assertEqual(lab.main(["keys", "setup"], runner=FakeRunner([])), 1)
        self.assertIn("in a terminal", err.getvalue())

    def test_guide_says_what_is_set_up_here(self):
        self.assertIn("not set up yet", self.show("--cli"))
        self.write({"nodes": ["alpha", "beta"], "vm_user": "kim", "provision": ["claude"]})
        text = self.show("--cli")
        self.assertNotIn("not set up yet", text)
        for part in ("alpha, beta", "kim", "claude"):
            self.assertIn(part, text)
        self.write({"nodes": [], "vm_user": "kim"})
        lab.Machines().save({"id": "m", "name": "nas"})
        self.assertIn("nas", self.show("--cli"))

    def test_guide_works_with_a_broken_config(self):
        self.write({"vm_cores": "many"})
        self.assertIn('"vm_cores" must be', self.show("--cli"))
        with open(self.path, "w") as f:
            f.write("{nonsense")
        text = self.show("--cli")
        self.assertIn(self.path, text)
        self.assertIn("## Set up", text)


if __name__ == "__main__":
    unittest.main()
