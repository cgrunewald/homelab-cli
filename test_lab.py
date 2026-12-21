import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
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
AUTH = json.dumps({"tokens": {"refresh_token": "r1"}})
AUTH2 = json.dumps({"tokens": {"refresh_token": "r2"}})


class FakeRunner:
    def __init__(self, vms):
        self.vms, self.calls, self.scripts, self.vm_calls = vms, [], [], []
        self.auth = ""          # the VM's ~/.codex/auth.json
        self.uuid = "4793d38e-fb8c-41a3-bdef-cdea0160d949"
        self.fail = None        # substring of a VM command that should fail

    def run(self, node, argv, timeout=60, connect_timeout=None):
        self.calls.append((node, [str(a) for a in argv]))
        s = " ".join(map(str, argv))
        if "cluster/resources" in s:
            return 0, json.dumps([v for v in self.vms if v["node"] == node]), ""
        if "/storage" in s:
            return 0, json.dumps([
                {"storage": "local", "type": "dir", "active": 1, "content": "iso"},
                {"storage": "local-lvm", "type": "lvmthin", "active": 1, "content": "images", "avail": 9},
                {"storage": "tank", "type": "zfspool", "active": 1, "content": "images", "avail": 5}]), ""
        if "network-get-interfaces" in s:
            addr = lambda ip: [{"ip-address-type": "ipv4", "ip-address": ip}]
            return 0, json.dumps([{"name": "docker0", "ip-addresses": addr("172.17.0.1")},
                                  {"name": "eth0", "ip-addresses": addr("192.168.8.50")}]), ""
        if s.startswith("pvesh get /nodes/") and "/config" in s:
            return 0, json.dumps({"smbios1": "uuid=" + self.uuid}), ""
        if "ssh_host_ed25519" in s:
            return 0, json.dumps({"exitcode": 0, "out-data": "ssh-ed25519 HOSTKEY root@x\n"}), ""
        return 0, "", ""

    def script(self, node, script, timeout=0):
        self.scripts.append((node, script))
        return 0

    def vm(self, ip, host_key, command, data=b"", **kw):
        self.vm_calls.append((ip, host_key, command, data.decode("utf-8", "replace")))
        if self.fail and self.fail in command:
            return 1, "", "boom"
        if command.startswith("cat ~/.ssh/id_ed25519.pub"):
            return 0, "ssh-ed25519 VMKEY host\n", ""
        if command.startswith("test -s ~/.codex/auth.json"):
            return 0, "yes\n" if self.auth else "", ""
        if ".auth.new" in command:
            self.auth = data.decode()
        if command == "cat ~/.codex/auth.json":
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
            "tags": tags, "type": "qemu"}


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
        l.add_codex = lambda name=None: added.append("codex")
        answers = iter(["", "n", "y"])
        with mock.patch("builtins.input", lambda q: next(answers)):
            self.call(l, "keys", "setup")
        self.assertEqual(added, ["main", "codex"])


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


class ProvisionTest(Base):
    def ready(self, **kw):
        l = self.make([vm(100, "a", **kw)])
        l.keys.add_claude("work", TOKEN)
        l.keys.add_codex("one", AUTH)
        return l

    def test_provision(self):
        l = self.ready(tags="mine")
        self.assertEqual(self.call(l, "provision", "a"), 0, self.err.getvalue())
        for ip, key, command, data in l.runner.vm_calls:
            self.assertEqual((ip, key), ("192.168.8.50", "ssh-ed25519 HOSTKEY"))
            self.assertNotIn(TOKEN, command)
            self.assertNotIn("r1", command)
        self.assertTrue(any("sr login claude work --token" in c and d == TOKEN for _, _, c, d in l.runner.vm_calls))
        self.assertEqual(l.runner.auth, AUTH)
        self.assertEqual([(k["title"], k["key"]) for k in self.gh_keys], [("lab/pve1/100/a", "ssh-ed25519 VMKEY")])
        self.assertIn(("pve1", ["qm", "set", "100", "--tags", "lab-managed;mine"]), l.runner.calls)
        self.assertNotIn(TOKEN, str(l.runner.calls) + self.out.getvalue() + self.err.getvalue())

        l.runner.auth = AUTH2  # refreshed on the VM; a second run must keep it
        self.assertEqual(self.call(l, "provision", "a"), 0)
        self.assertEqual(l.runner.auth, AUTH2)
        self.assertEqual(len(self.gh_keys), 1)

    def test_scripts_parse(self):
        for s in (lab.SETUP_SCRIPT, lab.SR_RELEASE_SCRIPT, lab.SR_TIDY):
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
