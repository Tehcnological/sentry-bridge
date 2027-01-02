import io.github.tehcnological.sentrybridge.NativeDiagnostics;
import io.github.tehcnological.sentrybridge.NativeGui;
import io.github.tehcnological.sentrybridge.ReceiverHttp;
import io.github.tehcnological.sentrybridge.Routes;
import io.github.tehcnological.sentrybridge.SensorHistory;
import io.github.tehcnological.sentrybridge.BridgeService;
import io.github.tehcnological.sentrybridge.Settings;
import io.github.tehcnological.sentrybridge.StatusText;
import java.io.File;
import java.util.HexFormat;
import org.json.JSONArray;
import org.json.JSONObject;

/** Run the actual compiled Android diagnostic classes on host-generated synthetic captures. */
public class AndroidDiagnosticsReplay {
    public static void main(String[] args) throws Exception {
        NativeDiagnostics d = NativeDiagnostics.INSTANCE;
        if (args[0].equals("frames")) {
            JSONArray frames = new JSONArray();
            for (var frame : d.frames(HexFormat.of().parseHex(args[1]))) {
                frames.put(new JSONObject().put("hex", d.hex(frame.getFirst())).put("crc", frame.getSecond()));
            }
            System.out.println(frames);
        } else if (args[0].equals("heartbeat")) {
            // One line per datagram: does it refresh GPS freshness in BridgeService?
            for (int i = 1; i < args.length; i++) System.out.println(d.hasHeartbeat(HexFormat.of().parseHex(args[i])));
        } else if (args[0].equals("lognames")) {
            // One line per receiver link: the decoded file name, or "-" when it is rejected.
            for (int i = 1; i < args.length; i++) { String name = d.logName(args[i]); System.out.println(name == null ? "-" : name); }
        } else if (args[0].equals("follow")) {
            // The follow rule and the network check, as tools/discovery.py follow_choice and on_network.
            String ipad = "192.168.4.19", other = "192.168.4.6";
            check(other.equals(d.followChoice(java.util.List.of(other), ipad)), "moves to the single other device");
            check(d.followChoice(java.util.List.of(), ipad) == null, "stays with none");
            check(d.followChoice(java.util.List.of(other, "192.168.4.7"), ipad) == null, "stays with several");
            check(ipad.equals(d.followChoice(java.util.List.of(other, ipad), ipad)), "keeps an EFB that answers again");
            // Several EFBs: a device already listed is never picked.
            check(other.equals(d.followChoice(java.util.List.of(other, "192.168.4.7"), ipad, java.util.Set.of(ipad, "192.168.4.7"))), "skips a listed device");
            check(d.followChoice(java.util.List.of("192.168.4.7"), ipad, java.util.Set.of(ipad, "192.168.4.7")) == null, "only listed devices: stays");
            var listed = java.util.List.of(java.net.InetAddress.getByName(ipad), java.net.InetAddress.getByName(other));
            check(java.util.Set.of(other).equals(d.answering(listed, () -> false, address -> address.getHostAddress().equals(other))), "checks each address");
            check(d.answering(listed, () -> true, address -> true).isEmpty(), "a cancelled check finds nothing");
            var local = (java.net.Inet4Address) java.net.InetAddress.getByName("192.168.4.4");
            check(d.onNetwork(local, "192.168.4.1"), "same network");
            check(!d.onNetwork((java.net.Inet4Address) java.net.InetAddress.getByName("10.0.0.7"), "192.168.4.1"), "other network");
            check(d.sweep(local, java.util.Set.of(), () -> true, address -> true).isEmpty(), "a cancelled sweep finds nothing");
            System.out.println("follow rule passed");
        } else if (args[0].equals("sensors")) {
            // args[1] is config/sensors.json; then one line per /stats message: the readings the app shows.
            JSONArray table = new JSONArray(java.nio.file.Files.readString(java.nio.file.Path.of(args[1])));
            for (int i = 2; i < args.length; i++) System.out.println(d.sensorValues(args[i], table));
        } else if (args[0].equals("history")) {
            // args[1] is tests/data/history-cases.json: one line per case, the history the app sends the screen.
            JSONArray cases = new JSONArray(java.nio.file.Files.readString(java.nio.file.Path.of(args[1])));
            for (int i = 0; i < cases.length(); i++) {
                JSONObject c = cases.getJSONObject(i);
                SensorHistory history = new SensorHistory(c.optInt("max", 600));
                JSONArray readings = c.getJSONArray("readings");
                for (int j = 0; j < readings.length(); j++) history.add(readings.getJSONArray(j).getDouble(0), readings.getJSONArray(j).getJSONObject(1));
                System.out.println(history.json());
            }
        } else if (args[0].equals("mode")) {
            System.out.println(d.describeMode(new JSONObject(args[1])));
        } else if (args[0].equals("power")) {
            var device = NativeGui.class.getDeclaredField("device");
            device.setAccessible(true);
            device.set(null, new JSONObject("{\"settings\":{\"Power\":{\"powerSavings\":true}}}"));
            var warning = NativeGui.INSTANCE.getPowerWarning();
            if (warning == null || !warning.contains("web settings")) throw new AssertionError("Missing native warning");
            var status = new BridgeService.Status();
            var running = status.getClass().getDeclaredField("running"); running.setAccessible(true); running.setBoolean(status, true);
            var statusWarning = status.getClass().getDeclaredField("warning"); statusWarning.setAccessible(true); statusWarning.set(status, warning);
            var notification = StatusText.class.getMethod("short", BridgeService.Status.class).invoke(StatusText.INSTANCE, status);
            if (!warning.equals(notification)) throw new AssertionError("Notification does not show the warning");
            device.set(null, new JSONObject("{\"settings\":{\"Power\":{\"powerSavings\":false}}}"));
            if (NativeGui.INSTANCE.getPowerWarning() != null) throw new AssertionError("Warning stayed on");
            System.out.println("Power Savings status and notification passed");
        } else if (args[0].equals("gps")) {
            // A fix is shown only while heartbeats are current, whatever other frames arrive.
            // {heartbeat age, GPS-valid bit}: absent, fresh valid, fresh invalid, expired
            for (double[] item : new double[][]{{-1.0, 1}, {1.0, 1}, {1.0, 0}, {5.0, 1}}) {
                double age = item[0];
                var stats = new int[12]; stats[1] = (int) item[1];
                var status = new BridgeService.Status();
                for (var field : new String[]{"running", "stats", "heartbeatAgeS", "lastRxAgeS", "wifi"}) {
                    var f = status.getClass().getDeclaredField(field); f.setAccessible(true);
                    switch (field) {
                        case "running", "wifi" -> f.setBoolean(status, true);
                        case "stats" -> f.set(status, stats);
                        case "heartbeatAgeS" -> f.setDouble(status, age);
                        default -> f.setDouble(status, 0.5);
                    }
                }
                var text = (String) StatusText.class.getMethod("short", BridgeService.Status.class).invoke(StatusText.INSTANCE, status);
                boolean fresh = age == 1.0 && stats[1] == 1;
                if (status.getGpsFresh() != fresh || text.endsWith("GPS OK") != fresh)
                    throw new AssertionError("GPS freshness wrong for heartbeat age " + age + ": " + text);
            }
            System.out.println("Heartbeat GPS freshness passed");
        } else if (args[0].equals("disk")) {
            var capture = NativeGui.class.getDeclaredField("capture"); capture.setAccessible(true);
            capture.set(null, new java.io.BufferedWriter(new java.io.StringWriter()) {
                @Override public void write(String s, int offset, int length) throws java.io.IOException { throw new java.io.IOException("Disk full"); }
                @Override public void close() throws java.io.IOException { throw new java.io.IOException("Disk full"); }
            });
            NativeGui.INSTANCE.record(new byte[]{126, 0, 126}, "192.168.4.1");
            if (NativeGui.INSTANCE.getRecording()) throw new AssertionError("Recording stayed active after a write failure");
            var error = NativeGui.class.getDeclaredField("captureError"); error.setAccessible(true);
            if (error.get(null) == null) throw new AssertionError("Storage failure is not exposed");
            System.out.println("Recording storage failure contained");
        } else if (args[0].equals("routes")) {
            var loopback = java.net.InetAddress.getByName("127.0.0.1");
            try { d.checkEndpoint(loopback, 4000, 4000); throw new AssertionError("Loopback accepted"); }
            catch (IllegalArgumentException expected) {}
            for (var network : java.util.Collections.list(java.net.NetworkInterface.getNetworkInterfaces())) {
                for (var link : network.getInterfaceAddresses()) {
                    var address = link.getAddress();
                    if (address instanceof java.net.Inet4Address) {
                        try { d.checkEndpoint(address, 4000, 4000); throw new AssertionError("Own interface accepted"); }
                        catch (IllegalArgumentException expected) {}
                    }
                    if (link.getBroadcast() != null && link.getNetworkPrefixLength() >= 0 && link.getNetworkPrefixLength() <= 30) {
                        try { d.checkEndpoint(link.getBroadcast(), 4001, 4000); throw new AssertionError("Broadcast accepted"); }
                        catch (IllegalArgumentException expected) {}
                    }
                }
            }
            d.checkEndpoint(loopback, 4001, 4000);
            System.out.println("Native route checks passed");
        } else if (args[0].equals("settings")) {
            var gui = new JSONObject().put("sentryIp", "192.168.4.1");
            // GUI settings saved without efbPort and no route yet keep the stored legacy port; new installs get 4000.
            if (Settings.Companion.fromGui(gui, null, 4001).getEfbPort() != 4001) throw new AssertionError("Legacy EFB port lost");
            if (Settings.Companion.fromGui(gui, null, 4000).getEfbPort() != 4000) throw new AssertionError("New install not on 4000");
            var selections = new JSONArray()
                .put(new JSONObject().put("id", "avare-android").put("port", 4001).put("address", "127.0.0.1"))
                .put(new JSONObject().put("id", "custom-gdl90").put("port", 43211).put("address", "127.0.0.1"));
            var old = new JSONObject().put("host", "android").put("platform", "android").put("topology", "same").put("selections", selections);
            var migrated = Settings.Companion.fromGui(gui, old.toString(), 4000);
            var route = new JSONObject(migrated.getRoutes());
            if (migrated.getEfbPort() != 4001 || !route.similar(new JSONObject("{\"host\":\"android\",\"thisDevice\":true,\"addresses\":[]}"))
                || !migrated.getEfbOnThisDevice()) throw new AssertionError("Old route not migrated: " + route);
            // A route saved before several EFBs becomes This device plus a list of addresses.
            String[][] upgrades = {
                {"{\"host\":\"android\",\"topology\":\"same\",\"address\":\"127.0.0.1\"}", "{\"host\":\"android\",\"thisDevice\":true,\"addresses\":[]}"},
                {"{\"host\":\"android\",\"topology\":\"network\",\"address\":\" 192.168.4.20 \"}", "{\"host\":\"android\",\"thisDevice\":false,\"addresses\":[\"192.168.4.20\"]}"},
                {"{\"host\":\"android\",\"topology\":\"network\",\"address\":\"\"}", "{\"host\":\"android\",\"thisDevice\":false,\"addresses\":[]}"},
            };
            for (String[] upgrade : upgrades) {
                var upgraded = Settings.Companion.fromGui(gui, upgrade[0], 4000);
                if (!new JSONObject(upgraded.getRoutes()).similar(new JSONObject(upgrade[1])))
                    throw new AssertionError("Upgraded " + upgrade[0] + " to " + upgraded.getRoutes());
                if (upgraded.getEfbOnThisDevice() != upgrade[1].contains("true")) throw new AssertionError("This device lost: " + upgrade[0]);
            }
            var current = "{\"host\":\"android\",\"thisDevice\":false,\"addresses\":[\"192.168.4.20\"]}";
            if (!current.equals(Settings.Companion.fromGui(gui, current, 4000).getRoutes())) throw new AssertionError("A current route was rewritten");
            if (!BridgeService.Companion.logSnapshot().toString().contains("127.0.0.1:43211")) throw new AssertionError("Dropped EFB not logged");
            var portless = new JSONObject(old.toString());
            portless.getJSONArray("selections").getJSONObject(0).remove("port");
            if (Settings.Companion.fromGui(gui, portless.toString(), 4001).getEfbPort() != 4001) throw new AssertionError("Portless route left the legacy port");
            System.out.println("Settings migration passed");
        } else if (args[0].equals("routecases")) {
            // tests/data/route-cases.json: the same routes and errors as tools/routes.py validate_route.
            var cases = new JSONArray(java.nio.file.Files.readString(java.nio.file.Path.of(args[1])));
            for (int i = 0; i < cases.length(); i++) {
                var item = cases.getJSONObject(i);
                var settings = Settings.Companion.fromGui(item.getJSONObject("settings"), null, 4000);
                String error = null; JSONArray routes = null;
                try { routes = Routes.INSTANCE.validate(item.getJSONObject("request"), settings).getJSONArray("routes"); }
                catch (IllegalArgumentException e) { error = e.getMessage(); }
                if (item.has("error") ? error == null || !error.contains(item.getString("error")) : routes == null || !routes.similar(item.getJSONArray("routes")))
                    throw new AssertionError(item.getString("name") + ": " + (error != null ? error : routes));
            }
            System.out.println("Route cases passed: " + cases.length());
        } else if (args[0].equals("newer")) {
            System.out.println(NativeGui.INSTANCE.newer(args[1], args[2]));
        } else if (args[0].equals("rebind")) {
            // The shared input moving to a new WiFi address: the new channel is bound and selected, the old one
            // closed; a failed bind keeps the old one open and selected.
            int port = Integer.parseInt(args[2]);
            try (var selector = java.nio.channels.Selector.open()) {
                var old = java.nio.channels.DatagramChannel.open();
                old.bind(new java.net.InetSocketAddress("127.0.0.1", port));
                old.configureBlocking(false);
                old.register(selector, java.nio.channels.SelectionKey.OP_READ);
                try {
                    BridgeService.Companion.rebound(old, selector, java.net.InetAddress.getByName("192.0.2.123"), port);
                    throw new AssertionError("Bound to an address this host does not have");
                } catch (java.io.IOException expected) { }
                if (!old.isOpen() || selector.keys().size() != 1) throw new AssertionError("Failed rebind lost the old input");
                var moved = BridgeService.Companion.rebound(old, selector, java.net.InetAddress.getByName(args[1]), port);
                var bound = (java.net.InetSocketAddress) moved.getLocalAddress();
                if (old.isOpen() || !bound.getAddress().getHostAddress().equals(args[1]) || bound.getPort() != port || moved.keyFor(selector) == null)
                    throw new AssertionError("Rebind gave " + bound);
                moved.close();
            }
            System.out.println("Shared input rebind passed");
        } else if (args[0].equals("sharedbind")) {
            // The service's network callback can report WiFi after the worker reaches the shared bind.
            var theUnsafe = sun.misc.Unsafe.class.getDeclaredField("theUnsafe"); theUnsafe.setAccessible(true);
            var service = (BridgeService) ((sun.misc.Unsafe) theUnsafe.get(null)).allocateInstance(BridgeService.class);
            var wifi = BridgeService.class.getDeclaredField("wifi"); wifi.setAccessible(true);
            // The bridge loop's rebind check asks without waiting: no WiFi must fail at once, not block the loop.
            var address = BridgeService.class.getDeclaredMethod("sharedAddress", Settings.class, long.class);
            address.setAccessible(true);
            var plain = Settings.Companion.fromGui(new JSONObject().put("sentryIp", args[1]).put("listenPort", Integer.parseInt(args[2])), null, 4000);
            long asked = System.nanoTime();
            try { address.invoke(service, plain, 0L); throw new AssertionError("No WiFi gave an address"); }
            catch (java.lang.reflect.InvocationTargetException expected) {
                if (!(expected.getCause() instanceof IllegalStateException)) throw expected;
            }
            if (System.nanoTime() - asked > 300_000_000L) throw new AssertionError("The no-wait check waited");
            var late = new Thread(() -> {
                try { Thread.sleep(400); wifi.set(service, new android.net.Network()); } catch (Exception e) { throw new RuntimeException(e); }
            });
            late.start();
            var bind = BridgeService.class.getDeclaredMethod("bindShared", java.nio.channels.DatagramChannel.class, Settings.class);
            bind.setAccessible(true);
            var settings = Settings.Companion.fromGui(new JSONObject().put("sentryIp", args[1]).put("listenPort", Integer.parseInt(args[2])), null, 4000);
            try (var rx = java.nio.channels.DatagramChannel.open()) {
                bind.invoke(service, rx, settings);
                var bound = (java.net.InetSocketAddress) rx.getLocalAddress();
                if (!bound.getAddress().getHostAddress().equals(args[1]) || bound.getPort() != Integer.parseInt(args[2]))
                    throw new AssertionError("Bound to " + bound);
            }
            late.join();
            System.out.println("Shared bind after a late WiFi callback passed");
        } else if (args[0].equals("recovery")) {
            var directory = NativeGui.class.getDeclaredField("directory"); directory.setAccessible(true); directory.set(null, new File(args[1]));
            var simulator = NativeGui.class.getDeclaredField("simulator"); simulator.setAccessible(true); simulator.setBoolean(null, true);
            var filesField = NativeGui.class.getDeclaredField("files"); filesField.setAccessible(true);
            var files = (JSONObject) filesField.get(null);
            for (int i = 0; i < 100; i++) files.put(String.format("%032x", i), new JSONObject().put("name", "kept.txt").put("kind", "report").put("complete", true));
            var restore = NativeGui.class.getDeclaredMethod("autoRestore"); restore.setAccessible(true);
            try { restore.invoke(NativeGui.INSTANCE); }
            catch (java.lang.reflect.InvocationTargetException expected) {
                // Android service/timing SDK stubs cannot verify packets on the host.
            }
            var publicMode = NativeGui.class.getDeclaredField("simPublic"); publicMode.setAccessible(true);
            if (!publicMode.getBoolean(null)) throw new AssertionError("File cap prevented the mode request");
            if (files.length() != 100) throw new AssertionError("Recovery removed saved files");
            var partialId = "f".repeat(32);
            files.put(partialId, new JSONObject().put("name", "partial.zip").put("kind", "backup").put("complete", false));
            var partial = new File(args[1], partialId + "-partial.zip"); java.nio.file.Files.writeString(partial.toPath(), "partial");
            var cleanup = NativeGui.class.getDeclaredMethod("discardNewFiles", java.util.Set.class); cleanup.setAccessible(true);
            cleanup.invoke(NativeGui.INSTANCE, java.util.Set.of());
            if (files.length() != 100 || partial.exists()) throw new AssertionError("Incomplete file cleanup failed");
            System.out.println("Native recovery request and file cleanup passed");
        } else if (args[0].equals("closing")) {
            // Exit during automatic restoration: the cancelled backup must not continue into the mode request.
            var directory = NativeGui.class.getDeclaredField("directory"); directory.setAccessible(true); directory.set(null, new File(args[1]));
            var simulator = NativeGui.class.getDeclaredField("simulator"); simulator.setAccessible(true); simulator.setBoolean(null, true);
            var closing = NativeGui.class.getDeclaredField("closing"); closing.setAccessible(true); closing.setBoolean(null, true);
            var restore = NativeGui.class.getDeclaredMethod("autoRestore"); restore.setAccessible(true);
            try {
                restore.invoke(NativeGui.INSTANCE);
                throw new AssertionError("Automatic restoration ran after Exit");
            } catch (java.lang.reflect.InvocationTargetException expected) {
                if (!"Sentry Bridge was closed.".equals(expected.getCause().getMessage())) throw expected;
            }
            var publicMode = NativeGui.class.getDeclaredField("simPublic"); publicMode.setAccessible(true);
            if (publicMode.getBoolean(null)) throw new AssertionError("Mode request sent after Exit");
            for (String line : BridgeService.Companion.logSnapshot())
                if (line.contains("continuing mode recovery")) throw new AssertionError("Cancelled backup treated as a failure: " + line);
            // A real (non-simulator) log download after Exit must stop before any WiFi/network call;
            // on this host, reaching wifi() would fail differently (no Android context).
            simulator.setBoolean(null, false);
            var download = NativeGui.class.getDeclaredMethod("downloadLog", String.class, java.io.OutputStream.class, int.class);
            download.setAccessible(true);
            var output = new java.io.ByteArrayOutputStream();
            try {
                download.invoke(NativeGui.INSTANCE, "first.csv", output, 1024);
                throw new AssertionError("Log download ran after Exit");
            } catch (java.lang.reflect.InvocationTargetException expected) {
                if (!"Sentry Bridge was closed.".equals(expected.getCause().getMessage())) throw expected;
            }
            if (output.size() != 0) throw new AssertionError("Log data written after Exit");
            // A WebSocket probe job after Exit fails as closed before WiFi/network access.
            var perform = NativeGui.class.getDeclaredMethod("performAction", String.class, JSONObject.class);
            perform.setAccessible(true);
            perform.invoke(NativeGui.INSTANCE, "websocket", new JSONObject().put("path", "/").put("seconds", 2.0));
            var jobField = NativeGui.class.getDeclaredField("job"); jobField.setAccessible(true);
            JSONObject job = (JSONObject) jobField.get(null);
            for (int i = 0; i < 100 && "running".equals(job.optString("state")); i++) {
                Thread.sleep(50);
                job = (JSONObject) jobField.get(null);
            }
            if (!"failed".equals(job.optString("state")) || !"Sentry Bridge was closed.".equals(job.optString("error"))) {
                System.err.println("WebSocket probe ran after Exit: " + job);
                System.exit(1);  // the job executor thread would keep a failed check running
            }
            System.out.println("Exit during automatic restoration, log download and WebSocket probe passed");
            System.out.flush();
            System.exit(0);  // NativeGui's job executor thread is not a daemon
        } else if (args[0].equals("handshake")) {
            // Exit while a slow peer sends an incomplete WebSocket handshake one byte every 200 ms, or ("quiet")
            // after a complete handshake from a peer that then sends nothing: the probe must stop as closed and
            // close its connection.
            boolean quiet = args.length > 2 && args[2].equals("quiet");
            var server = new java.net.ServerSocket(0, 1, java.net.InetAddress.getLoopbackAddress());
            var closing = new java.util.concurrent.atomic.AtomicBoolean(false);
            var sending = new java.util.concurrent.CountDownLatch(1);
            var peerSawClose = new java.util.concurrent.CountDownLatch(1);
            Thread peer = new Thread(() -> {
                try (var socket = server.accept()) {
                    var request = new java.io.BufferedReader(new java.io.InputStreamReader(socket.getInputStream()));
                    String key = "";
                    for (String line; !(line = request.readLine()).isEmpty(); )
                        if (line.toLowerCase().startsWith("sec-websocket-key:")) key = line.substring(18).trim();
                    var out = socket.getOutputStream();
                    if (quiet) {
                        var accept = java.util.Base64.getEncoder().encodeToString(java.security.MessageDigest.getInstance("SHA-1")
                            .digest((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").getBytes()));
                        out.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: "
                            + accept + "\r\n\r\n").getBytes()); out.flush();
                        sending.countDown();
                        while (socket.getInputStream().read() >= 0) {}  // until the probe closes its connection
                        throw new java.io.EOFException();
                    }
                    out.write("HTTP/1.1 101 Switching Protocols\r\nX-Slow: ".getBytes()); out.flush();
                    sending.countDown();
                    for (int i = 0; i < 100; i++) { out.write('x'); out.flush(); Thread.sleep(200); }
                } catch (Exception closed) { peerSawClose.countDown(); }
            });
            peer.setDaemon(true); peer.start();
            var settings = io.github.tehcnological.sentrybridge.Settings.Companion.fromGui(
                new JSONObject().put("sentryIp", "127.0.0.1").put("httpPort", server.getLocalPort()), null);
            var result = new java.util.concurrent.atomic.AtomicReference<Throwable>();
            Thread worker = new Thread(() -> {
                try {
                    d.websocket(new android.net.Network(), settings, "/", 30.0, new File(args[1], "handshake.jsonl"), text -> kotlin.Unit.INSTANCE, () -> {
                        if (closing.get()) throw new IllegalStateException("Sentry Bridge was closed.");
                        return kotlin.Unit.INSTANCE;
                    });
                } catch (Throwable error) { result.set(error); }
            });
            worker.setDaemon(true); worker.start();
            if (!sending.await(5, java.util.concurrent.TimeUnit.SECONDS)) { System.err.println("No handshake started"); System.exit(1); }
            Thread.sleep(500);  // the slow handshake is underway
            closing.set(true);
            worker.join(2000);
            var error = result.get();
            if (worker.isAlive() || error == null || !"Sentry Bridge was closed.".equals(error.getMessage())) {
                System.err.println("Probe did not stop on Exit (" + (quiet ? "quiet peer" : "handshake") + "): alive=" + worker.isAlive() + " result=" + error);
                System.exit(1);
            }
            if (!peerSawClose.await(3, java.util.concurrent.TimeUnit.SECONDS)) { System.err.println("Probe left its connection open"); System.exit(1); }
            System.out.println(quiet ? "Exit during a quiet WebSocket passed" : "Exit during a slow WebSocket handshake passed");
            System.exit(0);
        } else if (args[0].equals("discovery")) {
            // Find EFB: real UDP announcements into the compiled listener; repeats listed once.
            var probe = new java.net.DatagramSocket(0, java.net.InetAddress.getLoopbackAddress());
            int port = probe.getLocalPort(); probe.close();
            // The listener calls ensureOpen after binding; the sender waits for that instead of sleeping.
            var listening = new java.util.concurrent.CountDownLatch(1);
            Thread sender = new Thread(() -> {
                try (var socket = new java.net.DatagramSocket()) {
                    if (!listening.await(5, java.util.concurrent.TimeUnit.SECONDS)) throw new AssertionError("Listener never started");
                    var target = java.net.InetAddress.getLoopbackAddress();
                    for (String text : new String[]{"{\"App\":\"ForeFlight\",\"GDL90\":{\"port\":4000}}", "not json",
                            "{\"App\":\"Avare\",\"GDL90\":{\"port\":4001}}", "{\"App\":\"ForeFlight\",\"GDL90\":{\"port\":4000}}"}) {
                        byte[] data = text.getBytes("UTF-8");
                        socket.send(new java.net.DatagramPacket(data, data.length, target, port));
                    }
                } catch (Exception error) { throw new RuntimeException(error); }
            });
            sender.start();
            var found = d.listenForEfbs(port, 1.5, () -> { listening.countDown(); return kotlin.Unit.INSTANCE; }, data -> {
                try {
                    var json = new JSONObject(new String(data, "UTF-8"));
                    return json.getJSONObject("GDL90").getInt("port") + "\t" + json.optString("App", "?");
                } catch (Exception invalid) { return null; }
            }, (address, efbPort) -> true);
            sender.join();
            var expected = "[{\"app\":\"ForeFlight\",\"address\":\"127.0.0.1\",\"port\":4000},{\"app\":\"Avare\",\"address\":\"127.0.0.1\",\"port\":4001}]";
            if (!new JSONArray(expected).similar(found)) throw new AssertionError("Find EFB listed " + found);
            // Only valid Other device addresses are offered.
            if (d.efbCandidate(java.net.InetAddress.getLoopbackAddress(), 4000, "192.168.4.1", 4000)) throw new AssertionError("Loopback offered");
            if (d.efbCandidate(java.net.InetAddress.getByName("192.168.4.1"), 4000, "192.168.4.1", 4000)) throw new AssertionError("Receiver offered");
            if (!d.efbCandidate(java.net.InetAddress.getByName("192.168.4.20"), 4000, "192.168.4.1", 4000)) throw new AssertionError("Valid EFB refused");
            // WiFi selection: the interface whose subnet holds the receiver IP.
            byte[] receiver = {(byte) 192, (byte) 168, 4, 1};
            if (!d.sameIpv4Subnet(new byte[]{(byte) 192, (byte) 168, 4, 23}, 24, receiver)) throw new AssertionError("Same /24 not matched");
            if (d.sameIpv4Subnet(new byte[]{(byte) 192, (byte) 168, 5, 23}, 24, receiver)) throw new AssertionError("Other /24 matched");
            if (!d.sameIpv4Subnet(new byte[]{10, 0, 0, 1}, 32, new byte[]{10, 0, 0, 1})) throw new AssertionError("/32 not matched");
            if (d.sameIpv4Subnet(new byte[16], 64, receiver) || d.sameIpv4Subnet(new byte[]{10, 0, 0, 1}, 0, receiver))
                throw new AssertionError("Invalid input matched");
            // Running bridge: a remote EFB announcing port 4000 is offered with the default input port 4000.
            if (!d.efbCandidate(java.net.InetAddress.getByName("192.168.4.30"), 4000, "192.168.4.1", 4000)) throw new AssertionError("Remote port 4000 refused");
            // Its list is pruned after 30 s and holds at most DISCOVERY_LIMIT EFBs.
            var cache = new java.util.HashMap<java.net.InetSocketAddress, kotlin.Pair<String, Long>>();
            for (int round = 0; round < 4; round++) {
                long now = round * 40_000L;
                for (int host = 0; host < 32; host++)
                    d.rememberEfb(cache, new java.net.InetSocketAddress(java.net.InetAddress.getByName("192.168." + (4 + round) + "." + (host + 10)), 4001), "EFB", now);
                if (cache.size() != 32) throw new AssertionError("Round " + round + " kept " + cache.size());
                for (var heard : cache.values()) if (heard.getSecond() != now) throw new AssertionError("Expired entry kept");
            }
            for (int host = 0; host < 40; host++)
                d.rememberEfb(cache, new java.net.InetSocketAddress(java.net.InetAddress.getByName("192.168.9." + (host + 10)), 4001), "EFB", 200_000L);
            if (cache.size() != 32) throw new AssertionError("Limit not applied: " + cache.size());
            System.out.println("Find EFB listener, address filter, bounded list and WiFi subnet selection passed");
        } else if (args[0].equals("late-body")) {
            // The local UI server rejects a POST without the app session; the body arrives after that
            // decision. The client must still receive the 403, not a connection reset.
            var server = new java.net.ServerSocket(0, 1, java.net.InetAddress.getLoopbackAddress());
            var serve = NativeGui.class.getDeclaredMethod("serve", java.net.Socket.class); serve.setAccessible(true);
            Thread handler = new Thread(() -> {
                try (var accepted = server.accept()) { serve.invoke(NativeGui.INSTANCE, accepted); }
                catch (Exception error) { throw new RuntimeException(error); }
            });
            handler.setDaemon(true); handler.start();
            String status;
            try (var client = new java.net.Socket(java.net.InetAddress.getLoopbackAddress(), server.getLocalPort())) {
                client.setSoTimeout(5000);
                var out = client.getOutputStream();
                out.write(("POST /api/actions/stop HTTP/1.1\r\nHost: 127.0.0.1:8768\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n").getBytes());
                out.flush();
                Thread.sleep(300);
                out.write("{}".getBytes()); out.flush();
                status = new java.io.BufferedReader(new java.io.InputStreamReader(client.getInputStream())).readLine();
            }
            handler.join(5000); server.close();
            if (status == null || !status.contains(" 403 ")) throw new AssertionError("Rejected POST lost its reply: " + status);
            System.out.println("Local UI server late-body rejection passed");
        } else if (args[0].equals("receiver-http")) {
            testReceiverHttp();
            System.out.println("Receiver HTTP helper passed");
            System.out.flush();
            System.exit(0);  // NativeGui's job executor thread is not a daemon
        } else if (args[0].equals("weather")) {
            System.out.println(d.weather(new File(args[1]), new File(args[2]), Integer.parseInt(args[3]), Integer.parseInt(args[4])));
        } else if (args[0].equals("analyze")) {
            System.out.print(d.analyze(new File(args[1]), Integer.parseInt(args[2]), 2));
        } else throw new IllegalArgumentException("Unknown test operation");
    }

    private static void check(boolean ok, String what) {
        if (!ok) { System.err.println("Failed: " + what); System.exit(1); }
    }

    private interface SocketHandler {
        void handle(java.net.Socket socket) throws Exception;
    }

    private static java.net.ServerSocket startOnce(SocketHandler handler) throws Exception {
        var server = new java.net.ServerSocket(0, 4, java.net.InetAddress.getLoopbackAddress());
        Thread thread = new Thread(() -> {
            try (var s = server; var client = s.accept()) {
                client.setSoTimeout(5000);
                handler.handle(client);
            } catch (Exception ignored) { }
        });
        thread.setDaemon(true);
        thread.start();
        return server;
    }

    private static String readRequestHead(java.io.InputStream in) throws Exception {
        var head = new java.io.ByteArrayOutputStream();
        int matched = 0;
        byte[] marker = {'\r', '\n', '\r', '\n'};
        while (matched < 4) {
            int b = in.read();
            if (b < 0) break;
            head.write(b);
            matched = (b == marker[matched]) ? matched + 1 : (b == '\r' ? 1 : 0);
        }
        return head.toString(java.nio.charset.StandardCharsets.US_ASCII);
    }

    private static byte[] gzipBytes(byte[] raw) throws Exception {
        var out = new java.io.ByteArrayOutputStream();
        try (var gz = new java.util.zip.GZIPOutputStream(out)) {
            gz.write(raw);
        }
        return out.toByteArray();
    }

    private static void expectException(Runnable action, Class<? extends Throwable> type, String what) {
        try {
            action.run();
            check(false, what + " should have been rejected");
        } catch (Throwable t) {
            check(type.isInstance(t), what + " threw " + t + " instead of " + type.getSimpleName());
        }
    }

    private static void expectIllegalArgument(Runnable action, String what) {
        expectException(action, IllegalArgumentException.class, what);
    }

    private static void testReceiverHttp() throws Exception {
        ReceiverHttp rh = ReceiverHttp.INSTANCE;

        // 1. Literal private, link-local, and loopback IPv4 addresses are accepted without DNS.
        for (String okHost : new String[]{
            "127.0.0.1", "127.255.255.254",
            "10.0.0.1", "10.255.0.25",
            "172.16.0.1", "172.31.255.254",
            "192.168.4.1", "192.168.1.50",
            "169.254.1.1", "169.254.254.254"
        }) {
            var addr = rh.parsePrivateIpv4(okHost);
            check(okHost.equals(addr.getHostAddress()), "accepted " + okHost);
        }

        // 2. Public IPs, non-IP hostnames, reserved/multicast/broadcast, leading zeros, and CRLF are rejected.
        for (String badHost : new String[]{
            "", "localhost", "example.com", "api.github.com",
            "8.8.8.8", "1.1.1.1", "192.0.2.1", "100.64.0.1",
            "172.15.255.255", "172.32.0.1", "192.167.1.1", "192.169.1.1",
            "169.253.1.1", "169.255.1.1", "0.0.0.0", "224.0.0.1", "255.255.255.255",
            "010.0.0.1", "192.168.04.1", "192.168.4.256",
            " 192.168.4.1", "192.168.4.1\r\n", "::1", "[::1]", "192.168.4.1:80"
        }) {
            expectIllegalArgument(() -> rh.parsePrivateIpv4(badHost), "host " + badHost);
        }

        // 3. CRLF / header / method / path / port injection rejected before any socket connect.
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 80, "GET", "/?a=1\r\nHost: evil.com"), "CRLF path");
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 80, "GET", "/bad path"), "space path");
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 80, "GET", "/bad\u0000path"), "NUL path");
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 80, "GET", "//127.0.0.1/x"), "protocol-relative path");
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 80, "GET", "relative"), "non-slash path");
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 80, "GET", "/data/a#b"), "fragment path");
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 80, "GET", "/", java.util.Map.of("Accept-Encoding", "gzip\r\nX-Injected: 1")), "CRLF header value");
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 80, "GET", "/", java.util.Map.of("X-Bad\r\nName", "1")), "CRLF header name");
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 80, "GET", "/", java.util.Map.of("Host", "evil.com")), "forbidden Host header");
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 80, "GET", "/", java.util.Map.of("Transfer-Encoding", "chunked")), "forbidden TE header");
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 80, "GET\r\nEvil: 1", "/"), "CRLF method");
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 80, "CONNECT", "/"), "CONNECT method");
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 0, "GET", "/"), "port 0");
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", 65536, "GET", "/"), "port 65536");

        // 4. GET with Content-Length + Network.bindSocket invocation check.
        var capturedHead = new java.util.concurrent.atomic.AtomicReference<String>();
        var sGet = startOnce(client -> {
            capturedHead.set(readRequestHead(client.getInputStream()));
            byte[] resp = "{\"device\":\"Custom\"}".getBytes(java.nio.charset.StandardCharsets.UTF_8);
            var out = client.getOutputStream();
            out.write(("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + resp.length + "\r\n\r\n").getBytes(java.nio.charset.StandardCharsets.US_ASCII));
            out.write(resp);
            out.flush();
        });
        var boundCount = new java.util.concurrent.atomic.AtomicInteger(0);
        android.net.Network spyNet = new android.net.Network() {
            @Override public void bindSocket(java.net.Socket socket) { boundCount.incrementAndGet(); }
        };
        var getResp = rh.request(spyNet, "127.0.0.1", sGet.getLocalPort(), "GET", "/?action=get", java.util.Map.of("Accept-Encoding", "gzip"));
        check(boundCount.get() == 1, "network.bindSocket called");
        check(getResp.getStatusCode() == 200, "GET status 200");
        check("{\"device\":\"Custom\"}".equals(new String(getResp.getBody(), java.nio.charset.StandardCharsets.UTF_8)), "GET body");
        check(capturedHead.get().startsWith("GET /?action=get HTTP/1.1\r\n"), "GET request line");
        check(capturedHead.get().contains("Host: 127.0.0.1:" + sGet.getLocalPort() + "\r\n"), "Host header");
        check(capturedHead.get().contains("Connection: close\r\n"), "Connection close header");

        // 5. POST with JSON body.
        var postBody = new java.util.concurrent.atomic.AtomicReference<String>();
        var sPost = startOnce(client -> {
            var in = client.getInputStream();
            String head = readRequestHead(in);
            int cl = 0;
            for (String line : head.split("\r\n")) {
                if (line.toLowerCase(java.util.Locale.ROOT).startsWith("content-length:")) {
                    cl = Integer.parseInt(line.substring(15).trim());
                }
            }
            byte[] buf = new byte[cl];
            int at = 0;
            while (at < cl) {
                int n = in.read(buf, at, cl - at);
                if (n < 0) break;
                at += n;
            }
            postBody.set(new String(buf, 0, at, java.nio.charset.StandardCharsets.UTF_8));
            client.getOutputStream().write("HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
        });
        byte[] jsonBytes = "{\"publicGDL90\":true}".getBytes(java.nio.charset.StandardCharsets.UTF_8);
        var postResp = rh.request(null, "127.0.0.1", sPost.getLocalPort(), "POST", "/settings/?action=set",
            java.util.Map.of("Content-Type", "application/json"), jsonBytes);
        check(postResp.getStatusCode() == 200 && "OK".equals(new String(postResp.getBody(), java.nio.charset.StandardCharsets.UTF_8)), "POST response");
        check("{\"publicGDL90\":true}".equals(postBody.get()), "POST request body received");

        // 6. Transfer-Encoding: chunked with extension and trailer.
        var sChunked = startOnce(client -> {
            readRequestHead(client.getInputStream());
            client.getOutputStream().write(("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                + "5;ext=1\r\nhello\r\n6\r\n world\r\n0\r\nX-Trailer: ok\r\n\r\n").getBytes(java.nio.charset.StandardCharsets.US_ASCII));
        });
        var chunkedResp = rh.request(null, "127.0.0.1", sChunked.getLocalPort(), "GET", "/chunked");
        check("hello world".equals(new String(chunkedResp.getBody(), java.nio.charset.StandardCharsets.UTF_8)), "chunked body");

        // 7. EOF-delimited Connection: close body.
        var sEof = startOnce(client -> {
            readRequestHead(client.getInputStream());
            client.getOutputStream().write("HTTP/1.1 200 OK\r\nConnection: close\r\n\r\neof-payload".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
            client.getOutputStream().flush();
        });
        var eofResp = rh.request(null, "127.0.0.1", sEof.getLocalPort(), "GET", "/eof");
        check("eof-payload".equals(new String(eofResp.getBody(), java.nio.charset.StandardCharsets.UTF_8)), "EOF body");

        // 8. Gzip (Content-Length and chunked).
        byte[] gzPlain = gzipBytes("compressed-sentry-settings".getBytes(java.nio.charset.StandardCharsets.UTF_8));
        var sGz = startOnce(client -> {
            readRequestHead(client.getInputStream());
            var out = client.getOutputStream();
            out.write(("HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: " + gzPlain.length + "\r\n\r\n").getBytes(java.nio.charset.StandardCharsets.US_ASCII));
            out.write(gzPlain);
            out.flush();
        });
        var gzResp = rh.request(null, "127.0.0.1", sGz.getLocalPort(), "GET", "/gz");
        check("compressed-sentry-settings".equals(new String(gzResp.getBody(), java.nio.charset.StandardCharsets.UTF_8)), "gzip body");

        byte[] gzChunk = gzipBytes("chunked-gzip-payload".getBytes(java.nio.charset.StandardCharsets.UTF_8));
        var sGzChunk = startOnce(client -> {
            readRequestHead(client.getInputStream());
            var out = client.getOutputStream();
            out.write("HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nTransfer-Encoding: chunked\r\n\r\n".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
            out.write((Integer.toHexString(gzChunk.length) + "\r\n").getBytes(java.nio.charset.StandardCharsets.US_ASCII));
            out.write(gzChunk);
            out.write("\r\n0\r\n\r\n".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
            out.flush();
        });
        var gzChunkResp = rh.request(null, "127.0.0.1", sGzChunk.getLocalPort(), "GET", "/gzchunk");
        check("chunked-gzip-payload".equals(new String(gzChunkResp.getBody(), java.nio.charset.StandardCharsets.UTF_8)), "chunked gzip body");

        // 9. Redirects (3xx) are NEVER followed.
        var redirectHit = new java.util.concurrent.atomic.AtomicBoolean(false);
        var sRedirectTarget = new java.net.ServerSocket(0, 2, java.net.InetAddress.getLoopbackAddress());
        Thread targetThread = new Thread(() -> {
            try (var c = sRedirectTarget.accept()) { redirectHit.set(true); }
            catch (Exception ignored) { }
        });
        targetThread.setDaemon(true);
        targetThread.start();
        var sRedirect = startOnce(client -> {
            readRequestHead(client.getInputStream());
            client.getOutputStream().write(("HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:" + sRedirectTarget.getLocalPort()
                + "/secret\r\nContent-Length: 0\r\n\r\n").getBytes(java.nio.charset.StandardCharsets.US_ASCII));
        });
        var redirResp = rh.request(null, "127.0.0.1", sRedirect.getLocalPort(), "GET", "/redir");
        sRedirectTarget.close();
        check(redirResp.getStatusCode() == 302 && redirResp.getBody().length == 0 && !redirectHit.get(), "redirect not followed");

        // 10. Oversized responses rejected (Content-Length, chunked, gzip bomb, headers).
        var sBigCl = startOnce(client -> {
            readRequestHead(client.getInputStream());
            var out = client.getOutputStream();
            out.write("HTTP/1.1 200 OK\r\nContent-Length: 128\r\n\r\n".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
            out.write(new byte[128]);
        });
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", sBigCl.getLocalPort(), "GET", "/bigcl", java.util.Map.of(), null, 3000, 3000, 64), "oversized CL");

        var sBigChunk = startOnce(client -> {
            readRequestHead(client.getInputStream());
            var out = client.getOutputStream();
            out.write("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n80\r\n".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
            out.write(new byte[128]);
            out.write("\r\n0\r\n\r\n".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
        });
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", sBigChunk.getLocalPort(), "GET", "/bigchunk", java.util.Map.of(), null, 3000, 3000, 64), "oversized chunked");

        byte[] gzBomb = gzipBytes(new byte[4096]);
        var sGzBomb = startOnce(client -> {
            readRequestHead(client.getInputStream());
            var out = client.getOutputStream();
            out.write(("HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: " + gzBomb.length + "\r\n\r\n").getBytes(java.nio.charset.StandardCharsets.US_ASCII));
            out.write(gzBomb);
        });
        expectIllegalArgument(() -> rh.request(null, "127.0.0.1", sGzBomb.getLocalPort(), "GET", "/gzbomb", java.util.Map.of(), null, 3000, 3000, 64), "gzip bomb");

        var sBigHead = startOnce(client -> {
            readRequestHead(client.getInputStream());
            var out = client.getOutputStream();
            out.write("HTTP/1.1 200 OK\r\nX-Pad: ".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
            out.write("A".repeat(40000).getBytes(java.nio.charset.StandardCharsets.US_ASCII));
            out.write("\r\n\r\n".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
        });
        expectException(() -> rh.request(null, "127.0.0.1", sBigHead.getLocalPort(), "GET", "/bighead"),
            java.io.IOException.class, "oversized headers");

        // 11. Smuggling headers rejected (both TE and CL; conflicting CL).
        var sTeCl = startOnce(client -> {
            readRequestHead(client.getInputStream());
            client.getOutputStream().write("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Length: 5\r\n\r\n0\r\n\r\n".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
        });
        expectException(() -> rh.request(null, "127.0.0.1", sTeCl.getLocalPort(), "GET", "/tecl"),
            java.io.IOException.class, "TE+CL");

        var sDupCl = startOnce(client -> {
            readRequestHead(client.getInputStream());
            client.getOutputStream().write("HTTP/1.1 200 OK\r\nContent-Length: 5\r\nContent-Length: 10\r\n\r\nhello".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
        });
        expectException(() -> rh.request(null, "127.0.0.1", sDupCl.getLocalPort(), "GET", "/dupcl"),
            java.io.IOException.class, "conflicting CL");

        // 12. Timeout enforcement (stalled peer and slowloris header trickle).
        var sStall = startOnce(client -> {
            readRequestHead(client.getInputStream());
            Thread.sleep(2000);
        });
        expectException(() -> rh.request(null, "127.0.0.1", sStall.getLocalPort(), "GET", "/stall", java.util.Map.of(), null, 1000, 250, 1024),
            java.net.SocketTimeoutException.class, "stalled peer");

        var sTrickle = startOnce(client -> {
            readRequestHead(client.getInputStream());
            var out = client.getOutputStream();
            out.write("HTTP/1.1 200 OK\r\nX-Slow: ".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
            out.flush();
            for (int i = 0; i < 20; i++) {
                Thread.sleep(100);
                out.write('a');
                out.flush();
            }
        });
        expectException(() -> rh.request(null, "127.0.0.1", sTrickle.getLocalPort(), "GET", "/trickle", java.util.Map.of(), null, 1000, 300, 1024),
            java.net.SocketTimeoutException.class, "slowloris header trickle");

        // 13. NativeGui.http() and NativeGui.downloadLog() end-to-end on loopback + public IPv4 rejection.
        var closingField = NativeGui.class.getDeclaredField("closing"); closingField.setAccessible(true); closingField.setBoolean(null, false);
        var simField = NativeGui.class.getDeclaredField("simulator"); simField.setAccessible(true); simField.setBoolean(null, false);
        var sNative = new java.net.ServerSocket(0, 8, java.net.InetAddress.getLoopbackAddress());
        Thread nativeServer = new Thread(() -> {
            try (var srv = sNative) {
                for (int i = 0; i < 5; i++) {
                    try (var client = srv.accept()) {
                        client.setSoTimeout(5000);
                        String head = readRequestHead(client.getInputStream());
                        String first = head.split("\r\n", 2)[0];
                        var out = client.getOutputStream();
                        if (first.startsWith("GET /?action=get ")) {
                            byte[] b = "{\"device\":\"LoopbackSentry\"}".getBytes(java.nio.charset.StandardCharsets.UTF_8);
                            out.write(("HTTP/1.1 200 OK\r\nContent-Length: " + b.length + "\r\n\r\n").getBytes(java.nio.charset.StandardCharsets.US_ASCII));
                            out.write(b);
                        } else if (first.startsWith("POST /settings/?action=set ")) {
                            out.write("HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
                        } else if (first.startsWith("GET /data/small.csv ")) {
                            byte[] b = "t,co\n1,0\n".getBytes(java.nio.charset.StandardCharsets.UTF_8);
                            out.write(("HTTP/1.1 200 OK\r\nContent-Length: " + b.length + "\r\n\r\n").getBytes(java.nio.charset.StandardCharsets.US_ASCII));
                            out.write(b);
                        } else if (first.startsWith("GET /data/big.csv ")) {
                            byte[] b = "0123456789ABCDEF".getBytes(java.nio.charset.StandardCharsets.UTF_8);
                            out.write(("HTTP/1.1 200 OK\r\nContent-Length: " + b.length + "\r\n\r\n").getBytes(java.nio.charset.StandardCharsets.US_ASCII));
                            out.write(b);
                        } else if (first.startsWith("GET /data/redir.csv ")) {
                            out.write("HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1/other\r\nContent-Length: 0\r\n\r\n".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
                        }
                        out.flush();
                    }
                }
            } catch (Exception ignored) { }
        });
        nativeServer.setDaemon(true);
        nativeServer.start();

        NativeGui.INSTANCE.setConfig(Settings.Companion.fromGui(
            new JSONObject().put("sentryIp", "127.0.0.1").put("httpPort", sNative.getLocalPort()), null));
        byte[] statusBytes = NativeGui.INSTANCE.http("/?action=get", null, 65536);
        check("{\"device\":\"LoopbackSentry\"}".equals(new String(statusBytes, java.nio.charset.StandardCharsets.UTF_8)), "NativeGui.http GET");
        byte[] setBytes = NativeGui.INSTANCE.http("/settings/?action=set", new JSONObject().put("publicGDL90", true), 65536);
        check("OK".equals(new String(setBytes, java.nio.charset.StandardCharsets.UTF_8)), "NativeGui.http POST");

        var downloadLog = NativeGui.class.getDeclaredMethod("downloadLog", String.class, java.io.OutputStream.class, int.class);
        downloadLog.setAccessible(true);
        var smallOut = new java.io.ByteArrayOutputStream();
        JSONObject smallMeta = (JSONObject) downloadLog.invoke(NativeGui.INSTANCE, "small.csv", smallOut, 1024);
        check(!smallMeta.getBoolean("truncated") && smallMeta.getInt("bytes") == 9 && "t,co\n1,0\n".equals(smallOut.toString(java.nio.charset.StandardCharsets.UTF_8)), "downloadLog normal");

        var bigOut = new java.io.ByteArrayOutputStream();
        JSONObject bigMeta = (JSONObject) downloadLog.invoke(NativeGui.INSTANCE, "big.csv", bigOut, 10);
        check(bigMeta.getBoolean("truncated") && bigMeta.getInt("bytes") == 10 && "0123456789".equals(bigOut.toString(java.nio.charset.StandardCharsets.UTF_8)), "downloadLog truncated");

        var redirOut = new java.io.ByteArrayOutputStream();
        try {
            downloadLog.invoke(NativeGui.INSTANCE, "redir.csv", redirOut, 1024);
            check(false, "downloadLog redirect should fail");
        } catch (java.lang.reflect.InvocationTargetException expected) {
            check(expected.getCause() instanceof IllegalArgumentException
                && expected.getCause().getMessage().contains("HTTP 302")
                && redirOut.size() == 0, "downloadLog rejected 302");
        }

        // Public IPv4 configured in Settings must be refused by NativeGui.http() before any network I/O.
        NativeGui.INSTANCE.setConfig(Settings.Companion.fromGui(
            new JSONObject().put("sentryIp", "8.8.8.8").put("httpPort", 80), null));
        expectIllegalArgument(() -> NativeGui.INSTANCE.http("/?action=get", null, 65536), "NativeGui.http public IP");
    }
}
