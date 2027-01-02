"""Security regression tests for EFB auto-follow confirmation gating and Android cleartext scope.

Covers:
- EFB auto-follow confirmation: unauthenticated devices on receiver WiFi cannot silently
  switch live EFB routing or overwrite saved EFB target configuration across Desktop,
  Android, iOS, and Web UI. Candidates are surfaced as pending confirmation with explicit
  confirm and dismiss actions.
- Android network security: removes global android:usesCleartextTraffic="true" in favor of
  network_security_config.xml (<base-config cleartextTrafficPermitted="false">) permitting
  cleartext only for exact local loopback and receiver AP addresses, while update checks
  enforce HTTPS.
"""
import ipaddress
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ws_probe  # noqa: E402
from tools import gui_server  # noqa: E402
from tools.gui_server import Controller, Handler, LoopbackServer  # noqa: E402

gui_server.RELEASES = "http://127.0.0.1:9/"  # never contact GitHub in tests


def wait_for(predicate, seconds=6.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("Timed out waiting for expected condition")


def extract_block(text, anchor, brace_open="{", brace_close="}"):
    """Return the balanced braced block starting at the first brace after anchor."""
    idx = text.index(anchor)
    start = text.index(brace_open, idx)
    depth = 0
    for i in range(start, len(text)):
        ch = text[i]
        if ch == brace_open:
            depth += 1
        elif ch == brace_close:
            depth -= 1
            if depth == 0:
                return text[idx:i + 1]
    raise ValueError(f"Unbalanced block for {anchor}")


class TestDesktopEfbFollowConfirmation(unittest.TestCase):
    def setUp(self):
        for name, value in (("sweep", []), ("answers", True)):
            patcher = patch.object(gui_server.discovery, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        real_connect = ws_probe.connect

        def loopback_only(host, *args, **kwargs):
            if not ipaddress.IPv4Address(host).is_loopback:
                raise AssertionError(f"test tried to connect to non-loopback host {host}")
            return real_connect(host, *args, **kwargs)

        patcher = patch.object(ws_probe, "connect", loopback_only)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.c = Controller(self.tmp.name)

    def tearDown(self):
        self.c.close()
        self.tmp.cleanup()

    def _setup_follow(self, answering, swept, addresses=("192.168.4.19",), this_device=False):
        self.c.http = lambda *args, **kwargs: {}
        self.c._read_sensors = lambda *args: None
        self.c.local_address = lambda: "192.168.4.4"
        self.c.routes_request = dict(host="windows", thisDevice=this_device, addresses=list(addresses))
        self.c.save()
        self.c.runtime.routes = [("127.0.0.1", 4000)] * this_device + [(a, 4000) for a in addresses]
        self.c.runtime.forwarding = True
        self.c.runtime.active = lambda: True
        self.c.runtime.last_rx = time.monotonic() + 3600
        self.c.runtime.started_at = getattr(self.c.runtime, "started_at", 0) + 1
        sweep_fn = swept if callable(swept) else (lambda *args, **kwargs: list(swept))
        return (
            patch.object(gui_server, "EFB_CHECK_S", 0.05),
            patch.object(gui_server, "EFB_MISSES", 2),
            patch.object(gui_server.discovery, "answers", side_effect=lambda address: answering(address)),
            patch.object(gui_server.discovery, "sweep", side_effect=sweep_fn),
        )

    def _saved_addresses(self):
        saved = json.loads(self.c.config_path.read_text(encoding="utf-8"))
        return saved["routes"]["addresses"]

    def test_unauthenticated_candidate_is_pending_never_silently_switched_or_persisted(self):
        calls = []
        patches = self._setup_follow(
            lambda address: calls.append(address) or len(calls) <= 1,
            ["192.168.4.6"],
        )
        with patches[0], patches[1], patches[2], patches[3]:
            self.c._contact()
            wait_for(lambda: self.c.status().get("pendingFollow") is not None)
            # Let several additional check cycles run to confirm no delayed silent switch happens.
            time.sleep(0.25)
            status = self.c.status()
            self.assertEqual(
                status.get("pendingFollow"),
                {"from": "192.168.4.19", "to": "192.168.4.6", "port": 4000},
            )
            # Live route, in-memory request, and persisted gui-settings.json MUST remain untouched.
            self.assertEqual(self.c.runtime.routes, [("192.168.4.19", 4000)])
            self.assertEqual(self.c.routes_request["addresses"], ["192.168.4.19"])
            self.assertEqual(self._saved_addresses(), ["192.168.4.19"])

    def test_explicit_confirm_switches_route_and_persists_config(self):
        calls = []
        patches = self._setup_follow(
            lambda address: calls.append(address) or len(calls) <= 1,
            ["192.168.4.6"],
        )
        with patches[0], patches[1], patches[2], patches[3]:
            self.c._contact()
            wait_for(lambda: self.c.status().get("pendingFollow") is not None)
            # Mismatched target must be rejected (TOCTOU guard).
            with self.assertRaises(ValueError):
                self.c.action("follow-confirm", {"from": "192.168.4.19", "to": "192.168.4.99"})
            self.assertEqual(self.c.runtime.routes, [("192.168.4.19", 4000)])
            self.assertEqual(self._saved_addresses(), ["192.168.4.19"])

            result = self.c.action("follow-confirm", {"from": "192.168.4.19", "to": "192.168.4.6"})
            self.assertTrue(result.get("switched"))
            self.assertEqual(self.c.runtime.routes, [("192.168.4.6", 4000)])
            self.assertEqual(self.c.routes_request["addresses"], ["192.168.4.6"])
            self.assertEqual(self._saved_addresses(), ["192.168.4.6"])
            self.assertIsNone(self.c.status().get("pendingFollow"))

    def test_explicit_dismiss_keeps_route_and_suppresses_repeat_proposal(self):
        calls = []
        patches = self._setup_follow(
            lambda address: calls.append(address) or len(calls) <= 1,
            ["192.168.4.6"],
        )
        with patches[0], patches[1], patches[2], patches[3] as sweep:
            self.c._contact()
            wait_for(lambda: self.c.status().get("pendingFollow") is not None)
            result = self.c.action("follow-dismiss", {"from": "192.168.4.19", "to": "192.168.4.6"})
            self.assertTrue(result.get("dismissed"))
            self.assertIsNone(self.c.status().get("pendingFollow"))
            before = sweep.call_count
            wait_for(lambda: sweep.call_count >= before + 2)
            # Same dismissed candidate must NOT silently switch or re-surface while original remains silent.
            self.assertIsNone(self.c.status().get("pendingFollow"))
            self.assertEqual(self.c.runtime.routes, [("192.168.4.19", 4000)])
            self.assertEqual(self._saved_addresses(), ["192.168.4.19"])

    def test_original_efb_recovery_clears_pending_candidate(self):
        state = {"up": True}
        checks = []

        def answering(address):
            checks.append(address)
            return state["up"]

        patches = self._setup_follow(answering, ["192.168.4.6"])
        with patches[0], patches[1], patches[2], patches[3]:
            self.c._contact()
            wait_for(lambda: self.c.efb_states.get("192.168.4.19") == "answering")
            state["up"] = False
            wait_for(lambda: self.c.status().get("pendingFollow") is not None)
            state["up"] = True
            wait_for(lambda: self.c.status().get("pendingFollow") is None)
            self.assertEqual(self.c.runtime.routes, [("192.168.4.19", 4000)])
            self.assertEqual(self._saved_addresses(), ["192.168.4.19"])

    def test_subsequent_sweep_invalidation_clears_pending_candidate(self):
        calls = []
        sweeps = {"found": []}

        def swept(*args, **kwargs):
            return list(sweeps["found"])

        patches = self._setup_follow(
            lambda address: calls.append(address) or len(calls) <= 1,
            swept,
        )
        with patches[0], patches[1], patches[2], patches[3] as sweep:
            self.c._contact()
            # First sweep returns empty, marking 192.168.4.19 as reported.
            wait_for(lambda: sweep.call_count >= 1)
            self.assertIsNone(self.c.status().get("pendingFollow"))

            # Second sweep surfaces a unique replacement candidate.
            sweeps["found"] = ["192.168.4.6"]
            wait_for(
                lambda: self.c.status().get("pendingFollow")
                == {"from": "192.168.4.19", "to": "192.168.4.6", "port": 4000}
            )

            # Candidate vanishes on a subsequent sweep; pendingFollow must clear and reject confirm.
            sweeps["found"] = []
            wait_for(lambda: self.c.status().get("pendingFollow") is None)
            with self.assertRaises(ValueError):
                self.c.action("follow-confirm", {"from": "192.168.4.19", "to": "192.168.4.6"})

            # New unique candidate appears, then becomes ambiguous (two devices); must clear and reject.
            sweeps["found"] = ["192.168.4.7"]
            wait_for(
                lambda: self.c.status().get("pendingFollow")
                == {"from": "192.168.4.19", "to": "192.168.4.7", "port": 4000}
            )
            sweeps["found"] = ["192.168.4.7", "192.168.4.8"]
            wait_for(lambda: self.c.status().get("pendingFollow") is None)
            with self.assertRaises(ValueError):
                self.c.action("follow-confirm", {"from": "192.168.4.19", "to": "192.168.4.7"})
            self.assertEqual(self.c.runtime.routes, [("192.168.4.19", 4000)])
            self.assertEqual(self._saved_addresses(), ["192.168.4.19"])

    def test_multiple_silent_efbs_clears_pending_candidate(self):
        state = {"192.168.4.19": True, "192.168.4.20": True}
        patches = self._setup_follow(
            lambda address: state[address],
            ["192.168.4.6", "192.168.4.20"],
            addresses=("192.168.4.19", "192.168.4.20"),
        )
        with patches[0], patches[1], patches[2], patches[3]:
            self.c._contact()
            wait_for(
                lambda: self.c.efb_states.get("192.168.4.19") == "answering"
                and self.c.efb_states.get("192.168.4.20") == "answering"
            )
            state["192.168.4.19"] = False
            wait_for(
                lambda: self.c.status().get("pendingFollow")
                == {"from": "192.168.4.19", "to": "192.168.4.6", "port": 4000}
            )
            # Second listed EFB also goes silent: replacement is now ambiguous and must clear.
            state["192.168.4.20"] = False
            wait_for(lambda: self.c.status().get("pendingFollow") is None)
            with self.assertRaises(ValueError):
                self.c.action("follow-confirm", {"from": "192.168.4.19", "to": "192.168.4.6"})
            self.assertEqual(self.c.runtime.routes, [("192.168.4.19", 4000), ("192.168.4.20", 4000)])

    def test_dismissed_replacement_clears_previous_pending_candidate(self):
        calls = []
        sweeps = {"found": ["192.168.4.6"]}
        patches = self._setup_follow(
            lambda address: calls.append(address) or len(calls) <= 1,
            lambda *args, **kwargs: list(sweeps["found"]),
        )
        with patches[0], patches[1], patches[2], patches[3]:
            self.c._contact()
            wait_for(
                lambda: self.c.status().get("pendingFollow")
                == {"from": "192.168.4.19", "to": "192.168.4.6", "port": 4000}
            )
            self.c.action("follow-dismiss", {"from": "192.168.4.19", "to": "192.168.4.6"})
            self.assertIsNone(self.c.status().get("pendingFollow"))
            sweeps["found"] = ["192.168.4.7"]
            wait_for(
                lambda: self.c.status().get("pendingFollow")
                == {"from": "192.168.4.19", "to": "192.168.4.7", "port": 4000}
            )
            # .7 disappears and only previously dismissed .6 answers; stale .7 must clear.
            sweeps["found"] = ["192.168.4.6"]
            wait_for(lambda: self.c.status().get("pendingFollow") is None)
            with self.assertRaises(ValueError):
                self.c.action("follow-confirm", {"from": "192.168.4.19", "to": "192.168.4.7"})

    def test_http_api_follow_confirm_and_dismiss_require_session(self):
        server = LoopbackServer(("127.0.0.1", 0), Handler)
        server.controller = self.c
        port = server.server_port
        import threading

        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))

        calls = []
        patches = self._setup_follow(
            lambda address: calls.append(address) or len(calls) <= 1,
            ["192.168.4.6"],
        )
        with patches[0], patches[1], patches[2], patches[3]:
            self.c._contact()
            wait_for(lambda: self.c.status().get("pendingFollow") is not None)

            body = json.dumps({"from": "192.168.4.19", "to": "192.168.4.6"}).encode()
            unauth = Request(
                f"http://127.0.0.1:{port}/api/actions/follow-confirm",
                data=body,
                headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"},
            )
            with self.assertRaises(HTTPError) as ctx:
                urlopen(unauth, timeout=5)
            self.assertEqual(ctx.exception.code, 403)
            self.assertEqual(self.c.runtime.routes, [("192.168.4.19", 4000)])

            auth = Request(
                f"http://127.0.0.1:{port}/api/actions/follow-confirm",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Origin": f"http://127.0.0.1:{port}",
                    "Authorization": f"Bearer {self.c.token}",
                },
            )
            with urlopen(auth, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                payload = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(payload["switched"])
            self.assertEqual(self.c.runtime.routes, [("192.168.4.6", 4000)])


class TestCrossPlatformEfbFollowConfirmation(unittest.TestCase):
    def test_web_ui_surfaces_pending_follow_with_confirm_and_dismiss(self):
        html = (ROOT / "web/app.html").read_text(encoding="utf-8")
        js = (ROOT / "web/app.js").read_text(encoding="utf-8")
        self.assertIn('id="pending-follow"', html)
        self.assertIn('id="confirm-follow"', html)
        self.assertIn('id="dismiss-follow"', html)
        self.assertIn("pendingFollow", js)
        self.assertIn('"follow-confirm"', js)
        self.assertIn('"follow-dismiss"', js)

        node = shutil.which("node") or next(
            (p for p in (r"C:\Program Files\nodejs\node.exe",) if Path(p).is_file()), None
        )
        if node is not None:
            fn = extract_block(js, "function renderPendingFollow(")
            harness = f"""
class El {{ constructor(id) {{ this.id = id; this.hidden = true; this.disabled = false; this.textContent = ""; }} }}
const els = {{}};
const $ = id => els[id] || (els[id] = new El(id));
let pending = false;
{fn}
renderPendingFollow({{running: true, job: {{state: "idle"}}, pendingFollow: {{from: "192.168.4.19", to: "192.168.4.6", port: 4000}}}});
const shown = {{hidden: $("pending-follow").hidden, text: $("pending-follow-text").textContent,
               confirmDisabled: $("confirm-follow").disabled, dismissDisabled: $("dismiss-follow").disabled}};
renderPendingFollow({{running: true, job: {{state: "idle"}}, pendingFollow: null}});
const cleared = {{hidden: $("pending-follow").hidden}};
console.log(JSON.stringify({{shown, cleared}}));
"""
            # Generous timeout for cold Node.js startup on Windows CI runners (see test_web_route_sync.py).
            res = subprocess.run([node, "-"], input=harness, capture_output=True, text=True, encoding="utf-8", timeout=60)
            self.assertEqual(res.returncode, 0, res.stderr)
            out = json.loads(res.stdout)
            self.assertFalse(out["shown"]["hidden"])
            self.assertIn("192.168.4.19", out["shown"]["text"])
            self.assertIn("192.168.4.6", out["shown"]["text"])
            self.assertFalse(out["shown"]["confirmDisabled"])
            self.assertFalse(out["shown"]["dismissDisabled"])
            self.assertTrue(out["cleared"]["hidden"])

    def test_android_native_gui_gates_follow_behind_explicit_confirmation(self):
        kt = (ROOT / "android/app/src/main/java/io/github/tehcnological/sentrybridge/NativeGui.kt").read_text(encoding="utf-8")
        watch_efb = extract_block(kt, "private fun watchEfb()")
        # watchEfb() MUST NOT silently mutate BridgeService.targets or persist via save().
        self.assertNotIn("BridgeService.targets =", watch_efb)
        self.assertNotIn("save()", watch_efb)
        self.assertIn("pendingFollow", watch_efb)

        # status() must surface pendingFollow.
        status_fn = extract_block(kt, "fun status(): JSONObject")
        self.assertIn('"pendingFollow"', status_fn)

        # performAction must support explicit follow-confirm and follow-dismiss actions.
        perform = extract_block(kt, "private fun performAction(")
        self.assertIn('"follow-confirm"', perform)
        self.assertIn('"follow-dismiss"', perform)

    def test_ios_worker_model_view_gate_follow_behind_explicit_confirmation(self):
        worker = (ROOT / "ios/SentryBridge/BridgeWorker.swift").read_text(encoding="utf-8")
        model = (ROOT / "ios/SentryBridge/BridgeModel.swift").read_text(encoding="utf-8")
        view = (ROOT / "ios/SentryBridge/BridgeView.swift").read_text(encoding="utf-8")
        discovery = (ROOT / "ios/SentryBridge/EFBDiscovery.swift").read_text(encoding="utf-8")

        self.assertIn("struct PendingEFBFollow", discovery)
        self.assertIn("var pendingFollow: PendingEFBFollow?", worker)

        # BridgeWorker.follow() must record an unconfirmed pendingCandidate, NOT assign confirmedDestination.
        follow_fn = extract_block(worker, "private func follow(_ settings: BridgeSettings)")
        self.assertIn("pendingCandidate", follow_fn)
        self.assertIn("clearPendingCandidate(for: current)", follow_fn)
        self.assertNotIn("found.contains(current)", follow_fn)
        self.assertIsNone(re.search(r"\bconfirmedDestination\s*=(?!=)", follow_fn))
        self.assertIsNone(re.search(r"\bpendingDestination\s*=(?!=)", follow_fn))

        # BridgeWorker must expose explicit confirmFollow and dismissFollow methods.
        self.assertIn("func confirmFollow(", worker)
        self.assertIn("func dismissFollow(", worker)
        # process() must only replace destination from confirmedDestination.
        process_fn = extract_block(worker, "private func process(")
        self.assertIn("confirmedDestination", process_fn)
        self.assertIn("value.pendingFollow", process_fn)

        # BridgeModel must expose confirmPendingFollow and dismissPendingFollow.
        self.assertIn("func confirmPendingFollow()", model)
        self.assertIn("func dismissPendingFollow()", model)

        # BridgeView must surface confirmation and dismissal controls bound to model.snapshot.pendingFollow.
        self.assertIn("model.snapshot.pendingFollow", view)
        self.assertIn("model.confirmPendingFollow()", view)
        self.assertIn("model.dismissPendingFollow()", view)


class TestAndroidNetworkSecurityScope(unittest.TestCase):
    ANDROID_NS = "{http://schemas.android.com/apk/res/android}"

    def test_manifest_removes_global_cleartext_and_sets_network_security_config(self):
        manifest_path = ROOT / "android/app/src/main/AndroidManifest.xml"
        tree = ET.parse(manifest_path)
        app = tree.getroot().find("application")
        self.assertIsNotNone(app, "AndroidManifest.xml must have an <application> element")
        uses_cleartext = app.attrib.get(f"{self.ANDROID_NS}usesCleartextTraffic")
        self.assertNotEqual(
            uses_cleartext,
            "true",
            "Global android:usesCleartextTraffic='true' must be removed",
        )
        nsc = app.attrib.get(f"{self.ANDROID_NS}networkSecurityConfig")
        self.assertEqual(
            nsc,
            "@xml/network_security_config",
            "AndroidManifest.xml must reference @xml/network_security_config",
        )

    def test_network_security_config_xml_schema_and_strict_local_scope(self):
        nsc_path = ROOT / "android/app/src/main/res/xml/network_security_config.xml"
        self.assertTrue(nsc_path.is_file(), f"Missing {nsc_path}")
        tree = ET.parse(nsc_path)
        root = tree.getroot()
        self.assertEqual(root.tag, "network-security-config")

        # Must explicitly disable cleartext globally in <base-config>.
        base_configs = root.findall("base-config")
        self.assertEqual(len(base_configs), 1, "Expected exactly one <base-config>")
        self.assertEqual(
            base_configs[0].attrib.get("cleartextTrafficPermitted"),
            "false",
            "<base-config> must set cleartextTrafficPermitted='false'",
        )

        # Must never allow global or external cleartext.
        allowed_local_hosts = {"127.0.0.1", "localhost", "192.168.4.1", "192.168.10.1"}
        cleartext_domains = set()
        for dc in root.findall("domain-config"):
            if dc.attrib.get("cleartextTrafficPermitted") == "true":
                domains = dc.findall("domain")
                self.assertTrue(domains, "<domain-config cleartextTrafficPermitted='true'> must list explicit domains")
                for d in domains:
                    host = (d.text or "").strip()
                    self.assertEqual(
                        d.attrib.get("includeSubdomains"),
                        "false",
                        f"Domain {host} must set includeSubdomains='false'",
                    )
                    self.assertIn(
                        host,
                        allowed_local_hosts,
                        f"Unexpected cleartext host {host}; only exact loopback/Sentry AP hosts are allowed",
                    )
                    if host != "localhost":
                        ip = ipaddress.IPv4Address(host)
                        self.assertTrue(ip.is_loopback or ip.is_private, f"{host} must be loopback or RFC1918 private")
                    cleartext_domains.add(host)

        # All required local Sentry / loopback targets must be explicitly scoped.
        self.assertEqual(cleartext_domains, allowed_local_hosts)
        # External hosts like GitHub must never be permitted cleartext.
        self.assertNotIn("api.github.com", cleartext_domains)
        self.assertNotIn("github.com", cleartext_domains)

    def test_android_update_check_enforces_https_and_no_external_cleartext_urls(self):
        kt = (ROOT / "android/app/src/main/java/io/github/tehcnological/sentrybridge/NativeGui.kt").read_text(encoding="utf-8")
        # RELEASES constant must be https://api.github.com/...
        m = re.search(r'private const val RELEASES\s*=\s*"([^"]+)"', kt)
        self.assertIsNotNone(m, "RELEASES constant missing in NativeGui.kt")
        self.assertTrue(m.group(1).startswith("https://api.github.com/"), m.group(1))

        # checkUpdate() must enforce HttpsURLConnection and HTTPS protocol.
        check_update = extract_block(kt, "private fun checkUpdate()")
        self.assertIn("HttpsURLConnection", check_update)
        self.assertIn('protocol == "https"', check_update)
        self.assertIn('https://github.com/', check_update)

        # Every http:// literal across Android Kotlin source must be strictly loopback or config.sentryIp.
        kt_root = ROOT / "android/app/src/main/java"
        for kt_file in kt_root.rglob("*.kt"):
            text = kt_file.read_text(encoding="utf-8")
            for match in re.finditer(r'http://[^\s"\'\\]+', text):
                url = match.group(0)
                self.assertTrue(
                    url.startswith("http://127.0.0.1")
                    or url.startswith("http://${config.sentryIp}")
                    or url.startswith("http://$host"),
                    f"Unexpected cleartext URL literal {url!r} in {kt_file.name}",
                )

    def test_android_custom_receiver_http_uses_bounded_private_ipv4_client(self):
        native_gui = (
            ROOT / "android/app/src/main/java/io/github/tehcnological/sentrybridge/NativeGui.kt"
        ).read_text(encoding="utf-8")
        receiver_http = (
            ROOT / "android/app/src/main/java/io/github/tehcnological/sentrybridge/ReceiverHttp.kt"
        ).read_text(encoding="utf-8")

        # NativeGui must route receiver HTTP and log downloads through ReceiverHttp rather than
        # plain-HTTP HttpURLConnection, preserving default-deny network_security_config.xml.
        self.assertNotIn("HttpURLConnection", native_gui)
        http_fn = extract_block(native_gui, "fun http(")
        download_fn = extract_block(native_gui, "private fun downloadLog(")
        self.assertIn("ReceiverHttp.parsePrivateIpv4", http_fn)
        self.assertIn("ReceiverHttp.request(", http_fn)
        self.assertIn("ReceiverHttp.parsePrivateIpv4", download_fn)
        self.assertIn("ReceiverHttp.streamTo(", download_fn)

        # ReceiverHttp must validate literal private/link-local/loopback IPv4 ranges without DNS,
        # reject CRLF/forbidden headers, bound headers/bodies/timeouts, and never follow redirects.
        self.assertIn("InetAddress.getByAddress(", receiver_http)
        self.assertNotIn("InetAddress.getByName(", receiver_http)
        self.assertNotIn("import java.net.HttpURLConnection", receiver_http)
        self.assertNotIn("openConnection(", receiver_http)
        self.assertIn("b0 == 127", receiver_http)
        self.assertIn("b0 == 10", receiver_http)
        self.assertIn("b0 == 172 && b1 in 16..31", receiver_http)
        self.assertIn("b0 == 192 && b1 == 168", receiver_http)
        self.assertIn("b0 == 169 && b1 == 254", receiver_http)
        self.assertIn("MAX_HEADER_BYTES", receiver_http)
        self.assertIn("MAX_BODY_BYTES", receiver_http)
        self.assertIn("ChunkedInputStream", receiver_http)
        self.assertIn("FixedLengthInputStream", receiver_http)
        self.assertIn("socket.soTimeout", receiver_http)
        self.assertIn("Connection: close", receiver_http)

        # Android host diagnostics replay must exercise ReceiverHttp end-to-end.
        replay_java = (ROOT / "tests/jni/AndroidDiagnosticsReplay.java").read_text(encoding="utf-8")
        replay_py = (ROOT / "tools/test_android_diagnostics.py").read_text(encoding="utf-8")
        self.assertIn('"receiver-http"', replay_java)
        self.assertIn('"receiver-http"', replay_py)


if __name__ == "__main__":
    unittest.main()
