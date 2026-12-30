#!/usr/bin/env python3
"""Web remote for a Samsung Tizen TV. Listens on 127.0.0.1, and on the Wi-Fi only while sharing the remote is on."""
import base64, hashlib, hmac, ipaddress, json, os, re, secrets, socket, ssl, subprocess, sys, threading, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit
import websocket  # websocket-client
import media

HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.expanduser("~/.config/samsung-tv")
TOKEN = os.path.join(CONF, "lib-token.txt")
TVFILE = os.path.join(CONF, "tv.json")  # which TV: id, mac, ip, and the name the TV knows this app by
GUESTS = os.path.join(CONF, "guests.json")
PORT = int(os.environ.get("TV_PORT", "8765"))
GUEST_PORT = int(os.environ.get("TV_GUEST_PORT", "8767"))
direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class TVError(Exception):
    pass


def read(path, default=""):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def save(path, text):
    os.makedirs(CONF, mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def load(path):
    try:
        d = json.loads(read(path, "{}"))
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def networks():
    """This Mac's own addresses on home networks, leaving out VPN tunnels."""
    out, name = [], ""
    for line in subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True).stdout.splitlines():
        if line[:1].strip():
            name = line.split(":")[0]
        m = re.match(r"\s+inet (\S+)", line)
        if m and name.startswith("en") and ipaddress.ip_address(m[1]).is_private and not m[1].startswith("169.254."):
            out.append(m[1])
    return out


class TV:
    def __init__(self):
        c = load(TVFILE)
        self.id, self.mac, self.name = c.get("id", ""), c.get("mac", ""), c.get("name") or "TV Remote"
        self.ip = os.environ.get("TV_IP") or c.get("ip") or "0.0.0.0"
        self.ws = None
        self.lock = threading.RLock()
        self.retry_at = 0
        self.last_error = ""
        self.ime = False      # a text field is open on the TV
        self.ime_text = None  # what the TV says is in it
        self.primed = False
        self.pointer = None   # the TV turns its pointer on while the browser is in front
        self.browsing = threading.Lock()

    def info(self, ip=None, timeout=2):
        try:
            with direct.open(f"http://{ip or self.ip}:8001/api/v2/", timeout=timeout) as r:
                d = json.load(r)["device"]
            if d.get("type") != "Samsung SmartTV" or not d.get("duid") or self.id not in ("", d["duid"]):
                return None
            if not self.id and not ip:
                self.remember(self.ip, d)
            return d
        except Exception:
            return None

    def find(self):
        """First start, or the router gave the TV a new address: look for it on this Mac's networks."""
        hosts = [f"{n}.{h}" for n in dict.fromkeys(a.rsplit(".", 1)[0] for a in networks()) for h in range(1, 255)]
        with ThreadPoolExecutor(40) as ex:
            for ip, d in ex.map(lambda h: (h, self.info(h, 1.5)), hosts):
                if d:
                    self.remember(ip, d)
                    return True
        return False

    def remember(self, ip, d):
        self.ip, self.id, self.mac = ip, d["duid"], d.get("wifiMac") or self.mac
        save(TVFILE, json.dumps({"id": self.id, "mac": self.mac, "ip": ip, "name": self.name}))

    def connect(self, wait=8):
        with self.lock:
            if self.ws:
                return self.ws
            if time.time() < self.retry_at:
                raise TVError(self.last_error)
            token = read(TOKEN)
            url = f"wss://{self.ip}:8002/api/v2/channels/samsung.remote.control?name={base64.b64encode(self.name.encode()).decode()}"
            ws = None
            try:
                ws = websocket.create_connection(
                    url + (f"&token={token}" if token else ""), timeout=5, http_no_proxy=["*"],
                    enable_multithread=True, sslopt={"cert_reqs": ssl.CERT_NONE, "check_hostname": False})
                end = time.time() + wait
                while True:
                    left = end - time.time()
                    if left <= 0:
                        raise TVError("The TV did not answer. Look for an Allow popup on its screen.")
                    ws.settimeout(left)
                    m = json.loads(ws.recv())
                    ev = m.get("event")
                    if ev == "ms.channel.connect":
                        new = str((m.get("data") or {}).get("token") or "")
                        if new and new != token:
                            save(TOKEN, new)
                        break
                    if ev in ("ms.channel.unauthorized", "ms.channel.timeOut"):
                        raise TVError(f"The TV refused this Mac. Allow '{self.name}' in the TV's Device Connection Manager.")
                ws.settimeout(None)
            except Exception as e:
                if ws:
                    ws.close()
                self.last_error = str(e) if isinstance(e, TVError) else "Cannot reach the TV. Is it on?"
                # Do not hammer the TV: that is what would cause repeated popups.
                self.retry_at = time.time() + (30 if isinstance(e, TVError) else 3)
                raise TVError(self.last_error)
            self.ws = ws
            threading.Thread(target=self.drain, args=(ws,), daemon=True).start()
            return ws

    def drain(self, ws):
        try:
            while True:
                raw = ws.recv()
                if not raw:
                    break
                m = json.loads(raw)
                ev = m.get("event")
                if ev in ("ms.remote.touchEnable", "ms.remote.touchDisable"):
                    self.pointer = ev.endswith("Enable")
                elif ev == "ms.remote.imeStart":
                    self.ime, self.ime_text, self.primed = True, None, False
                elif ev == "ms.remote.imeEnd":
                    self.ime, self.primed = False, False
                elif ev == "ms.remote.imeUpdate":
                    self.ime = True
                    try:
                        self.ime_text = base64.b64decode(m.get("data") or "").decode()
                    except (ValueError, TypeError):
                        pass
        except Exception:
            pass
        self.drop(ws)

    def drop(self, ws):
        with self.lock:
            if self.ws is ws:
                self.ws = None
                self.ime = self.primed = False
        try:
            ws.close()
        except Exception:
            pass

    def send(self, method, params):
        msg = json.dumps({"method": method, "params": params})
        for attempt in (1, 2):
            ws = self.connect()
            try:
                ws.send(msg)
                return
            except Exception:
                self.drop(ws)
        raise TVError("Lost the connection to the TV.")

    def key(self, k, cmd="Click"):
        self.send("ms.remote.control", {"Cmd": cmd, "DataOfCmd": k, "Option": "false", "TypeOfRemote": "SendRemoteKey"})

    def move(self, x, y):
        self.send("ms.remote.control", {"Cmd": "Move", "Position": {"x": x, "y": y, "Time": "0"}, "TypeOfRemote": "ProcessMouseDevice"})

    def click(self, right=False):
        self.send("ms.remote.control", {"Cmd": "RightClick" if right else "LeftClick", "TypeOfRemote": "ProcessMouseDevice"})

    def text(self, t):
        """Replaces the whole content of the text field open on the TV."""
        if not self.primed:
            self.send("ms.channel.emit", {"event": "custom.remote.textReceived", "to": "broadcast"})
            self.primed = True
        self.send("ms.remote.control", {"Cmd": base64.b64encode(t.encode()).decode(), "DataOfCmd": "base64", "TypeOfRemote": "SendInputString"})

    def launch(self, app, meta="", kind="DEEP_LINK"):
        self.send("ms.channel.emit", {"event": "ed.apps.launch", "to": "host",
                                      "data": {"action_type": kind, "appId": app, "metaTag": meta}})

    def until(self, test, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if test():
                return True
            time.sleep(0.1)
        return bool(test())

    def open_browser(self):
        self.connect()
        self.until(lambda: self.pointer is not None, 1)
        if not self.pointer:
            unknown = self.pointer is None  # just connected: the browser may already be in front
            self.key("KEY_CONVERGENCE")  # the WWW button
            if not self.until(lambda: self.pointer, 5 if unknown else 9) and not unknown:
                raise TVError("The TV browser did not open.")
            time.sleep(2)

    def open_url(self, url, done=lambda: False):
        """Open the TV browser, click its address bar with the pointer and type the address."""
        if not self.browsing.acquire(blocking=False):
            raise TVError("The TV browser is already being opened.")
        try:
            self.open_browser()
            if self.until(done, 2):
                return
            for x, y in ((350, 60), (350, 60), (350, 45), (350, 80), (600, 60), (350, 110), (900, 60)):
                for _ in range(4):
                    self.move(-900, -900)  # into the top left corner, then out to the target
                    time.sleep(0.06)
                left, top = x, y
                while left > 0 or top > 0:
                    dx, dy = min(left, 150), min(top, 150)
                    self.move(dx, dy)
                    left, top = left - dx, top - dy
                    time.sleep(0.05)
                time.sleep(0.25)
                self.click()
                if self.until(lambda: self.ime, 1.8):
                    break
            else:
                raise TVError("Could not find the address bar in the TV browser.")
            time.sleep(0.6)
            self.text(url)
            time.sleep(0.9)
            self.send("ms.remote.control", {"TypeOfRemote": "SendInputEnd"})
        finally:
            self.browsing.release()

    def volume(self, value=None):
        act = "GetVolume" if value is None else "SetVolume"
        extra = "" if value is None else f"<DesiredVolume>{value}</DesiredVolume>"
        svc = "urn:schemas-upnp-org:service:RenderingControl:1"
        body = ('<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                f'<u:{act} xmlns:u="{svc}"><InstanceID>0</InstanceID><Channel>Master</Channel>{extra}</u:{act}></s:Body></s:Envelope>')
        req = urllib.request.Request(f"http://{self.ip}:9197/upnp/control/RenderingControl1", body.encode(),
                                     {"Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{svc}#{act}"'})
        try:
            with direct.open(req, timeout=4) as r:
                m = re.search(r"<CurrentVolume>(\d+)", r.read().decode())
        except Exception:
            raise TVError("The TV did not accept the volume request.")
        return int(m[1]) if m else value

    def wake(self):
        if not self.mac:
            raise TVError("Connect to the TV once while it is on. Then this app can turn it on.")
        packet = b"\xff" * 6 + bytes.fromhex(self.mac.replace(":", "")) * 16
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for _ in range(3):
            for host in (self.ip.rsplit(".", 1)[0] + ".255", self.ip):
                try:
                    s.sendto(packet, (host, 9))
                except OSError:
                    pass
        s.close()


def channels():
    """The channels that come with the app, then your own list in ~/.config/samsung-tv/channels.json."""
    with open(os.path.join(HERE, "channels.json"), encoding="utf-8") as f:
        out = json.load(f)
    try:
        with open(os.path.join(CONF, "channels.json"), encoding="utf-8") as f:
            out += [c for c in json.load(f) if c.get("id") and c.get("name") and str(c.get("url", "")).startswith("http")]
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError, TypeError) as e:
        media.log("your channel list could not be read", repr(e))
    return out


class Guests:
    """Phones and other computers on the same Wi-Fi. Off until switched on; each device signs in with the PIN."""

    def __init__(self):
        c = load(GUESTS)
        self.on, self.pin, self.devices = bool(c.get("on")), str(c.get("pin") or ""), c.get("devices") or []
        self.srv, self.ip, self.lock, self.fails, self.wait = None, "", threading.RLock(), 0, 0
        self.share = bool(c.get("share"))
        r = subprocess.run(["/usr/sbin/scutil", "--get", "LocalHostName"], capture_output=True, text=True)
        self.host = r.stdout.strip().lower()

    def store(self):
        save(GUESTS, json.dumps({"on": self.on, "share": self.share, "pin": self.pin, "devices": self.devices}))

    def certificate(self, ip):
        """A certificate made on this Mac. Browsers warn about it once, because no company vouches for it."""
        crt, key, conf = (os.path.join(CONF, "guest." + x) for x in ("crt", "key", "cnf"))
        text = ("[req]\ndistinguished_name=d\nx509_extensions=e\nprompt=no\n[d]\nCN=TV Remote\n[e]\n"
                f"subjectAltName=IP:{ip},DNS:{self.host or 'localhost'}.local\nbasicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n")
        if read(conf) != text.strip() or not os.path.exists(crt) or not os.path.exists(key):
            save(key, "")  # created private before the key is written into it
            save(conf, text)
            subprocess.run(["/usr/bin/openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", "800",
                            "-config", conf, "-keyout", key, "-out", crt], check=True, capture_output=True, timeout=30)
        c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        c.load_cert_chain(crt, key)
        return c

    def serve(self):
        """Listen on the network the TV is on, and follow this Mac to a new address."""
        with self.lock:
            ip = ""
            if self.on:
                net = tv.ip.rsplit(".", 1)[0] + "."
                ip = next((a for a in networks() if a.startswith(net)), "")
            if ip == self.ip and (self.srv or not ip):
                return
            if self.srv:
                threading.Thread(target=self.srv.shutdown, daemon=True).start()
                self.srv.server_close()
                self.srv = None
            self.ip = ""
            if ip:
                try:
                    self.srv = GuestServer((ip, GUEST_PORT), GuestHandler)
                    try:
                        self.srv.tls = self.certificate(ip)
                    except (OSError, subprocess.SubprocessError) as e:
                        media.log("certificate", e)
                    self.ip = ip
                    threading.Thread(target=self.srv.serve_forever, daemon=True).start()
                except OSError as e:
                    media.log("guest server", e)

    def set(self, on=None, new_pin=False, remove=None, share=None):
        with self.lock:
            if share is not None:
                self.share = share
                if not share and fast.owner:
                    fast.stop()
            if on is not None:
                self.on = on
            if new_pin or not self.pin:
                self.pin, self.devices = f"{secrets.randbelow(10**6):06}", []
            if remove is not None:
                self.devices = [d for d in self.devices if d["id"] != remove]
            self.store()
            self.serve()

    def login(self, name, pin):
        with self.lock:
            if time.time() < self.wait:
                raise TVError("Too many wrong PINs. Wait a minute and try again.")
            if not self.pin or not hmac.compare_digest(pin.encode(), self.pin.encode()):
                self.fails += 1
                if self.fails % 5 == 0:
                    self.wait = time.time() + 60
                raise TVError("Wrong PIN.")
            self.fails = 0
            token = secrets.token_urlsafe(32)
            self.devices = self.devices[-29:] + [{"id": secrets.token_hex(4), "name": name or "Unnamed device",
                                                  "key": hashlib.sha256(token.encode()).hexdigest()}]
            self.store()
            return token

    def known(self, token):
        h = hashlib.sha256(token.encode()).hexdigest()
        return next((d["id"] for d in self.devices if token and hmac.compare_digest(h, d["key"])), "")

    def share_url(self):
        return f"https://{self.ip}:{GUEST_PORT}" if self.share and self.srv and self.srv.tls else ""

    def view(self):
        return {"on": self.on, "pin": self.pin if self.on else "", "url": f"http://{self.ip}:{GUEST_PORT}" if self.srv else "",
                "share": self.share, "shareUrl": self.share_url(),
                "devices": [{"id": d["id"], "name": d["name"]} for d in self.devices]}


tv = TV()
player = media.Player(tv)
fast = media.Fast(tv)


def num(v, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        raise ValueError("bad number")
    return int(max(lo, min(hi, v)))


def act(path, b):
    if path == "/api/key":
        if not re.fullmatch(r"KEY_[A-Z0-9_]{1,24}", str(b.get("key"))) or b["key"] == "KEY_FACTORY":
            raise ValueError("bad key")
        tv.key(b["key"])
    elif path == "/api/move":
        tv.move(num(b.get("x"), -900, 900), num(b.get("y"), -900, 900))
    elif path == "/api/click":
        tv.click(bool(b.get("right")))
    elif path == "/api/text":
        tv.text(str(b.get("text", ""))[:500])
    elif path == "/api/enter":
        if tv.ime:
            tv.send("ms.remote.control", {"TypeOfRemote": "SendInputEnd"})
        else:
            tv.key("KEY_ENTER")
    elif path == "/api/choose":
        p = media.choose()
        if p:
            player.play_files(p)
        return {"chosen": bool(p)}
    elif path == "/api/share":
        return {"id": player.start_share(bool(b.get("audio", True)))}
    elif path == "/api/fast":
        if b.get("sdp"):
            if player.phase != "idle":
                player.control("stop")
            return {"sdp": fast.connect(str(b["sdp"]))}
        fast.stop()
    elif path == "/api/drop":
        found, missing = [], 0
        for f in (b.get("files") or [])[:500]:
            near = dict.fromkeys(os.path.dirname(x) for x in reversed(found))
            try:
                found.append(media.locate(str(f.get("name", ""))[:300], num(f.get("size"), 0, 2**50), num(f.get("modified"), 0, 2**50), near))
            except media.MediaError:
                missing += 1
                if missing == 3:  # each miss is a slow search
                    break
        if not found:
            raise media.MediaError("Could not find that on this Mac. Click to choose the files instead.")
        player.subtitle(found[0]) if len(found) == 1 and found[0].lower().endswith(media.SUB_EXT) else player.play_files(found)
    elif path == "/api/slide":
        player.slide = num(b.get("seconds"), 3, 60)
    elif path == "/api/live":
        c = next((c for c in channels() if c["id"] == b.get("id")), None)
        if not c:
            raise ValueError("That channel is not in the list.")
        player.watch(c["name"], c["url"])
    elif path == "/api/subfile":
        p = media.choose("a subtitle file", False)
        if p:
            player.subtitle(p[0])
    elif path == "/api/sub":
        i = num(b.get("i"), -1, 500)
        player.subtitle(None if i < 0 else i)
    elif path == "/api/guests":
        guests.set(b.get("on") if isinstance(b.get("on"), bool) else None, bool(b.get("newPin")), b.get("remove"),
                   b.get("share") if isinstance(b.get("share"), bool) else None)
        return guests.view()
    elif path == "/api/play":
        player.play(str(b.get("src", "")))
    elif path == "/api/media":
        if b.get("cmd") not in ("pause", "resume", "seek", "stop", "next", "prev", "item"):
            raise ValueError("bad command")
        player.control(b["cmd"], num(b.get("value"), 0, 360000) if b["cmd"] in ("seek", "item") else None)
    elif path == "/api/url":
        u = str(b.get("url", "")).strip()
        if "://" not in u:
            u = "https://" + u
        p = urlsplit(u)
        if p.scheme not in ("http", "https") or not p.hostname:
            raise ValueError("Not a web address")
        tv.open_url(u)
    elif path == "/api/fastopen":
        fast.serve()
        if not fast.srv:
            raise TVError("Fast mode could not start on this Mac.")
        if player.phase != "idle":
            player.control("stop")
        if fast.ready():
            tv.open_browser()  # the page also keeps running behind the TV's Home screen
            tv.until(lambda: not fast.ready(), 1)
        if not fast.ready():
            tv.open_url(f"http://{fast.ip}:{fast.PORT}", fast.ready)
            if not tv.until(fast.ready, 5):
                tv.key("KEY_ENTER")
                if not tv.until(fast.ready, 9):
                    raise TVError("The TV browser did not load the Fast mode page.")
        return {"ready": True}
    elif path == "/api/browser":
        tv.open_browser()
    elif path == "/api/app":
        if not re.fullmatch(r"[A-Za-z0-9._-]{3,60}", str(b.get("id"))):
            raise ValueError("bad app")
        tv.launch(b["id"], "", "NATIVE_LAUNCH" if b["id"].startswith("org.tizen") else "DEEP_LINK")
    elif path == "/api/volume":
        return {"volume": tv.volume(num(b.get("value"), 0, 100))}
    elif path == "/api/wake":
        tv.wake()
    elif path == "/api/retry":
        tv.retry_at = 0
        if not tv.info():
            tv.find()
        tv.connect(wait=35)
    else:
        return None
    return {}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, code, data, ctype="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        """Refuse other websites that try to reach this server through the browser."""
        return self.headers.get("Host") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    guest = False

    def page(self):
        with open(os.path.join(HERE, "index.html"), "rb") as f:
            return f.read()

    def do_GET(self):
        if not self.local():
            return self.reply(403, {"error": "forbidden"})
        if self.path == "/":
            return self.reply(200, self.page(), "text/html; charset=utf-8")
        if self.path == "/vazirmatn.woff2":
            with open(os.path.join(HERE, "vazirmatn.woff2"), "rb") as f:
                return self.reply(200, f.read(), "font/woff2")
        if self.path == "/api/channels":
            return self.reply(200, [{k: c.get(k, "") for k in ("id", "name", "local", "group")} for c in channels() if not (self.guest and c.get("private"))])
        if self.path == "/api/queue":
            return self.reply(200, [x["title"] for x in player.queue])
        if self.path == "/api/media":
            st = player.status()
            if self.guest and st["channel"] and any(c.get("private") and c["name"] == st["title"] for c in channels()):
                st["title"] = "Live TV"
            return self.reply(200, {**st, "ime": tv.ime, "imeText": tv.ime_text,
                                    "fast": fast.ready(), "fastUrl": f"{fast.ip}:{fast.PORT}" if fast.srv else "", "stats": fast.stats})
        if self.path == "/api/status":
            if not self.guest:
                fast.serve()
                guests.serve()
            d = tv.info()
            out = {"on": bool(d) and d.get("PowerState", "on") == "on", "linked": bool(tv.ws)}
            if not self.guest:
                out["guests"] = guests.view()
            else:
                out["shareUrl"] = guests.share_url()
            if out["on"]:
                try:
                    out["volume"] = tv.volume()
                except TVError:
                    pass
            return self.reply(200, out)
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        if self.path.startswith("/api/share/") and self.local() and self.headers.get("X-TV") == "1" and 0 <= size < 30_000_000:
            data = self.rfile.read(size)
            try:
                player.chunk(self.path[11:], data)
                return self.reply(200, {"ok": True})
            except media.MediaError as e:
                return self.reply(409, {"error": str(e)})
        raw = self.rfile.read(size) if 0 <= size <= 200000 else b""
        if not self.local() or self.headers.get("X-TV") != "1":
            self.close_connection = True
            return self.reply(403, {"error": "forbidden"})
        try:
            out = act(self.path, json.loads(raw or b"{}"))
            self.reply(200, {"ok": True, **out}) if out is not None else self.reply(404, {"error": "not found"})
        except (TVError, media.MediaError) as e:
            self.reply(502, {"error": str(e)})
        except (ValueError, AttributeError) as e:
            self.reply(400, {"error": str(e)})


LOGIN = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>TV Remote</title>
<style>:root{color-scheme:light dark}body{font:17px system-ui;display:grid;place-items:center;min-height:90vh;margin:0;padding:20px;box-sizing:border-box}
form{display:grid;gap:14px;width:min(320px,100%)}h1{font-size:24px;margin:0}label{display:grid;gap:5px}input,button{font:inherit;padding:12px;border-radius:12px;border:1px solid #8888}
button{background:#2463c4;color:#fff;border:0;font-weight:600}p{margin:0;min-height:1.4em}</style>
<form id="f"><h1>TV Remote</h1><label>Your name<input id="n" maxlength="40" required autocomplete="name"></label>
<label>PIN from the Mac<input id="p" inputmode="numeric" maxlength="6" required autocomplete="off"></label><button>Connect</button><p id="m" role="alert"></p></form>
<script>f.onsubmit=async e=>{e.preventDefault();try{const r=await fetch('/login',{method:'POST',headers:{'Content-Type':'application/json','X-TV':'1'},body:JSON.stringify({name:n.value,pin:p.value.trim()})});
if(r.ok)location.reload();else m.textContent=(await r.json()).error}catch{m.textContent='The Mac did not answer.'}}</script></html>""".encode()


def public_link(u):
    """Guests may play links from the internet, not files on this Mac or devices on this network."""
    p = urlsplit(u.strip())
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError("Paste a web link.")
    try:
        found = {x[4][0] for x in socket.getaddrinfo(p.hostname, p.port or 443, type=socket.SOCK_STREAM)}
    except OSError:
        raise ValueError("Could not find that website.")
    # 198.18.0.0/15 is what VPN apps with fake DNS answer for ordinary websites.
    if any(not ipaddress.ip_address(a).is_global and ipaddress.ip_address(a) not in ipaddress.ip_network("198.18.0.0/15") for a in found):
        raise ValueError("That link is on the local network.")


class GuestHandler(Handler):
    guest = True
    timeout = 30
    ALLOWED = {"/api/" + x for x in ("key", "move", "click", "text", "enter", "play", "live", "slide", "media", "sub", "url", "app", "browser", "volume", "wake", "retry")}
    SHARING = ("/api/fastopen", "/api/fast", "/api/share")

    def local(self):
        return self.headers.get("Host", "").lower() in (f"{guests.ip}:{GUEST_PORT}", f"{guests.host}.local:{GUEST_PORT}")

    def signed_in(self):
        m = re.search(r"(?:^|;\s*)tv=([\w-]+)", self.headers.get("Cookie") or "")
        return guests.known(m[1]) if m else ""

    def page(self):
        return super().page().replace(b"<header>", b"<script>document.documentElement.classList.add('guest')</script><header>", 1)

    def do_GET(self):
        if self.local() and not self.signed_in():
            return self.reply(200, LOGIN, "text/html; charset=utf-8") if self.path == "/" else self.reply(401, {"error": "Sign in again."})
        super().do_GET()

    def upload(self, size):
        """Pieces of a guest's own video, a subtitle file, or their live screen."""
        me = self.signed_in()
        limit = 30_000_000 if self.path.startswith("/api/share/") else 5_000_000
        if not me or not 0 <= size <= limit or self.path.startswith("/api/share/") and not guests.share:
            self.close_connection = True
            return self.reply(401 if not me else 403, {"error": "Sign in again." if not me else "Not allowed."})
        data = self.rfile.read(size)
        try:
            if self.path.startswith("/api/share/"):
                player.chunk(self.path[11:], data)
                return self.reply(200, {"ok": True})
            if self.path == "/api/subup":
                name = os.path.basename(unquote(self.headers.get("X-Name", "")))[-80:]
                if not name.lower().endswith(media.SUB_EXT):
                    raise media.MediaError("Choose an .srt, .vtt, .ass or .ssa file.")
                os.makedirs(media.CACHE, exist_ok=True)
                f = os.path.join(media.CACHE, f"tv-guest-{secrets.token_hex(4)} {name}")
                with open(f, "wb") as o:
                    o.write(data)
                player.subtitle(f, name)
                return self.reply(200, {"ok": True})
            k = player.pull(self.path[10:], me, int(self.headers.get("X-File", "-1")), int(self.headers.get("X-Block", "-1")), data)
            self.reply(409, {"error": "This has stopped."}) if k is None else self.reply(200, {"file": k[0], "block": k[1]})
        except media.MediaError as e:
            self.reply(409, {"error": str(e)})
        except ValueError:
            self.reply(400, {"error": "bad request"})

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        if self.local() and self.headers.get("X-TV") == "1" and self.path.startswith(("/api/share/", "/api/pull/", "/api/subup")):
            return self.upload(size)
        if not self.local() or self.headers.get("X-TV") != "1" or not 0 <= size <= 200000:
            self.close_connection = True
            return self.reply(403, {"error": "forbidden"})
        raw = self.rfile.read(size)
        try:
            b = json.loads(raw or b"{}")
            if self.path == "/login":
                token = guests.login(str(b.get("name", "")).strip()[:40], str(b.get("pin", ""))[:20])
                self.send_response(200)
                self.send_header("Set-Cookie", f"tv={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age=31536000")
                self.send_header("Content-Length", "0")
                return self.end_headers()
            me = self.signed_in()
            if not me:
                return self.reply(401, {"error": "Sign in again."})
            if self.path in self.SHARING and guests.share:
                if self.path != "/api/fast":
                    return self.reply(200, {"ok": True, **act(self.path, b)})
                if b.get("sdp"):
                    if player.phase != "idle":
                        player.control("stop")
                    return self.reply(200, {"ok": True, "sdp": fast.connect(str(b["sdp"]), self.client_address[0], me)})
                if fast.owner == me:  # a guest can only stop their own screen
                    fast.stop()
                return self.reply(200, {"ok": True})
            if self.path == "/api/remote":
                return self.reply(200, {"id": player.play_remote([f for f in (b.get("files") or [])[:500] if isinstance(f, dict)], me)})
            if self.path not in self.ALLOWED:
                return self.reply(403, {"error": "Only the Mac can do that."})
            if self.path == "/api/live" and any(c.get("private") and c["id"] == b.get("id") for c in channels()):
                return self.reply(403, {"error": "That channel is not in the list."})
            if self.path == "/api/play":
                public_link(str(b.get("src", "")))
            self.reply(200, {"ok": True, **(act(self.path, b) or {})})
        except (TVError, media.MediaError) as e:
            self.reply(502, {"error": str(e)})
        except (ValueError, AttributeError) as e:
            self.reply(400, {"error": str(e)})


class GuestServer(ThreadingHTTPServer):
    """One address for http and https: browsers only allow screen sharing on encrypted pages."""
    daemon_threads = True
    tls = None

    def finish_request(self, request, client_address):
        request.settimeout(30)
        if request.recv(1, socket.MSG_PEEK) != b"\x16":  # the first byte of every encrypted visit
            return super().finish_request(request, client_address)
        if self.tls:
            with self.tls.wrap_socket(request, server_side=True) as secure:
                super().finish_request(secure, client_address)

    def handle_error(self, *a):
        pass


guests = Guests()


def follow_parent():
    """Started by the Mac app: stop when the app goes away."""
    sys.stdin.buffer.read()
    player.cancel()
    os._exit(0)


def startup():
    if not tv.info():
        tv.find()
    guests.serve()


if __name__ == "__main__":
    if os.environ.get("TV_APP"):
        threading.Thread(target=follow_parent, daemon=True).start()
    threading.Thread(target=startup, daemon=True).start()
    print(f"TV remote: http://127.0.0.1:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
