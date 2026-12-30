"""Play a Mac file (video or music) or a web video on the TV over DLNA."""
import glob, hashlib, json, os, re, secrets, shutil, socket, subprocess, threading, time, unicodedata, urllib.request
from concurrent.futures import ThreadPoolExecutor
from html import escape
from urllib.parse import urljoin
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CACHE = os.path.expanduser("~/Library/Caches/tv-dashboard")
direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class MediaError(Exception):
    pass


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def tool(name):
    p = shutil.which(name) or f"/opt/homebrew/bin/{name}"
    if not os.path.exists(p):
        raise MediaError(f"{name} is not installed on this Mac.")
    return p


def secs(t):
    m = re.fullmatch(r"(\d+):(\d\d):(\d\d(?:\.\d+)?)", t or "")
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0


class Remote:
    """A file on a guest's device. Their page sends the pieces that are asked for, while the video plays."""
    BLOCK = 1 << 20

    def __init__(self, name, size, owner):
        self.id, self.name, self.size, self.owner = secrets.token_hex(8), os.path.basename(name) or "Video", size, owner
        self.cv, self.have, self.want, self.closed, self.srv = threading.Condition(), {}, {}, False, None

    def serve(self):
        """An address on this Mac only, so ffmpeg can read the file too."""
        self.srv, url = file_server("127.0.0.1", "127.0.0.1", self, "application/octet-stream")
        return url

    def close(self):
        with self.cv:
            self.closed = True
            self.have.clear()
            self.cv.notify_all()
        if self.srv:
            threading.Thread(target=self.srv.shutdown, daemon=True).start()
            self.srv.server_close()

    def next(self, block, data):
        """The page hands in one piece and is told which one to send next (-1: none yet)."""
        with self.cv:
            if block >= 0 and self.want.pop(block, None) is not None:
                if len(data) == min(self.BLOCK, self.size - block * self.BLOCK):
                    self.have[block] = data
                    while len(self.have) > 48:
                        self.have.pop(next(iter(self.have)))
                self.cv.notify_all()
            end = time.time() + 15
            while not self.closed:
                now = time.time()
                k = next((k for k, asked in self.want.items() if now - asked > 10), None)
                if k is not None:
                    self.want[k] = now
                    return k
                if now > end:
                    return -1
                self.cv.wait(min(2, max(0.05, end - now)))
            return None

    def block(self, k):
        with self.cv:
            for n in range(k, min(k + 6, (self.size - 1) // self.BLOCK + 1)):  # and read a little ahead
                if n not in self.have:
                    self.want.setdefault(n, 0)
            self.cv.notify_all()
            end = time.time() + 25
            while k not in self.have:
                if self.closed or time.time() > end:
                    raise OSError("the other device stopped sending")
                self.want.setdefault(k, 0)
                self.cv.wait(1)
            data = self.have.pop(k)
            self.have[k] = data  # most recently used last
            return data

    def open(self):
        return RemoteReader(self)


class RemoteReader:
    def __init__(self, remote):
        self.r, self.pos = remote, 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def seek(self, pos):
        self.pos = pos

    def read(self, n):
        n = min(n, self.r.size - self.pos)
        if n <= 0:
            return b""
        k, at = divmod(self.pos, self.r.BLOCK)
        data = self.r.block(k)[at:at + n]
        self.pos += len(data)
        return data


PLACES = os.path.expanduser("~/.config/samsung-tv/places.json")
KINDS = {"picture": (".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".tif", ".tiff", ".bmp", ".avif"),
         "music": (".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".aif", ".aiff", ".wma"),
         "video": (".mp4", ".mkv", ".mov", ".m4v", ".avi", ".ts", ".m2ts", ".mts", ".webm", ".wmv", ".mpg", ".mpeg", ".flv", ".vob", ".3gp")}


def kind_of(name):
    ext = os.path.splitext(name)[1].lower()
    return next((k for k, exts in KINDS.items() if ext in exts), "")


def in_order(items, name):
    """Episode 2 comes before episode 10."""
    return sorted(items, key=lambda x: [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"([0-9]+)", name(x).lower())])


def load_places():
    try:
        with open(PLACES, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def to_jpeg(src, out, w=3840, h=2160, pad=False):
    """Make a JPEG the TV can show, turned the right way up. The original is not changed."""
    # sips reads every format macOS knows, such as HEIC; ffmpeg then applies the camera's rotation.
    raw, jpg = out + "-raw.jpg", out + ".jpg"
    subprocess.run(["/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", "95", src, "--out", raw], capture_output=True, timeout=60)
    if not os.path.exists(raw):
        return ""
    vf = f"scale=w='min({w},iw)':h='min({h},ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"
    if pad:
        vf = f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={w}:{h}:-1:-1,setsar=1"
    subprocess.run([tool("ffmpeg"), "-v", "error", "-y", "-i", raw, "-frames:v", "1", "-map_metadata", "-1", "-vf", vf,
                    "-pix_fmt", "yuvj420p", "-q:v", "2", jpg], capture_output=True, timeout=60)
    os.remove(raw)
    return jpg if os.path.exists(jpg) else ""


def size_of(src):
    return src.size if isinstance(src, Remote) else os.path.getsize(src)


def open_src(src):
    return src.open() if isinstance(src, Remote) else open(src, "rb")


def file_server(ip, tv_ip, path, ctype, caption=""):
    """Serve this one file, at a random address, to the TV only."""
    url_path = f"/{secrets.token_hex(8)}{os.path.splitext(path.name if isinstance(path, Remote) else path)[1].lower()}"

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_HEAD(self):
            self.do_GET(False)

        def do_GET(self, body=True):
            if self.client_address[0] != tv_ip or self.path != url_path:
                self.close_connection = True
                return self.send_error(403)
            size = size_of(path)
            m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
            a, z = 0, size - 1
            if m and (m[1] or m[2]):
                if m[1]:
                    a = int(m[1])
                    z = min(int(m[2]), z) if m[2] else z
                else:
                    a = max(0, size - int(m[2]))
                if a > z:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
            else:
                m = None
            self.send_response(206 if m else 200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(z - a + 1))
            self.send_header("Accept-Ranges", "bytes")
            if m:
                self.send_header("Content-Range", f"bytes {a}-{z}/{size}")
            self.send_header("transferMode.dlna.org", "Streaming")
            self.send_header("contentFeatures.dlna.org", "DLNA.ORG_OP=01;DLNA.ORG_CI=0")
            if caption:
                self.send_header("CaptionInfo.sec", caption)
            self.end_headers()
            if ctype == "smi/caption" and body:
                log("the TV fetched the subtitles")
            if body:
                left = z - a + 1
                try:
                    with open_src(path) as f:
                        f.seek(a)
                        while left > 0:
                            chunk = f.read(min(262144, left))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            left -= len(chunk)
                except OSError:
                    self.close_connection = True

    class S(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, *a):
            pass

    s = S((ip, 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://{ip}:{s.server_port}{url_path}"


LIVE = "DLNA.ORG_OP=10;DLNA.ORG_CI=1;DLNA.ORG_FLAGS=01700000000000000000000000000000"


def live_server(ip, tv_ip, cmd, total, on_start, caption="", channel=None):
    """Stream ffmpeg's output straight to the TV, converting only as fast as it plays."""
    url_path = f"/{secrets.token_hex(8)}.ts"
    procs, closed = set(), threading.Event()
    ready = [channel] if channel else []  # a channel is already running: (process, its first bytes)
    if channel:
        procs.add(channel[0])

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_HEAD(self):
            self.do_GET(False)

        def do_GET(self, body=True):
            self.close_connection = True
            if self.client_address[0] != tv_ip or self.path != url_path:
                return self.send_error(403)
            m = re.search(r"npt=(\d+):(\d+):(\d+)|npt=(\d+)", self.headers.get("TimeSeekRange.dlna.org") or "")
            start = 0
            if m:
                start = int(m[4]) if m[4] else int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
            self.send_response(206 if m else 200)
            self.send_header("Content-Type", "video/mpeg")
            if total > 0:
                self.send_header("TimeSeekRange.dlna.org", f"npt={start}.000-{total}.000/{total}.000")
                self.send_header("X-Seek-Range", f"npt={start}.000-{total}.000/{total}.000")
                self.send_header("MediaInfo.sec", f"SEC_Duration={total * 1000};")
            self.send_header("Connection", "close")
            self.send_header("transferMode.dlna.org", "Streaming")
            self.send_header("contentFeatures.dlna.org", SHARE if channel else LIVE)
            if caption:
                self.send_header("CaptionInfo.sec", caption)
            self.end_headers()
            if not body:
                return
            on_start(start)
            again = True
            while again:
                began = time.time()
                try:
                    p, head = ready.pop()
                except IndexError:
                    p, head = subprocess.Popen(cmd(start), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL), b""
                    procs.add(p)
                try:
                    self.wfile.write(head)
                    while chunk := p.stdout.read1(188 * 1024):
                        self.wfile.write(chunk)
                    # A channel that drops out after playing for a while is picked up again.
                    again = channel and not closed.is_set() and time.time() - began > 10
                except OSError:
                    again = False
                finally:
                    p.kill()
                    p.wait()
                    procs.discard(p)

    class S(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, *a):
            pass

        def server_close(self):
            super().server_close()
            closed.set()
            for p in list(procs):
                p.kill()

    s = S((ip, 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://{ip}:{s.server_port}{url_path}"


SHARE = "DLNA.ORG_OP=00;DLNA.ORG_CI=1;DLNA.ORG_FLAGS=8D500000000000000000000000000000"


class Share:
    """Live screen: the page sends recorded chunks, ffmpeg repacks them, the TV reads the result."""

    # The TV fills a buffer of about 4.5 s before it starts. Playing the first FAST_FOR seconds
    # at 1/SPEED empties most of it. Below roughly 2 s left, this TV freezes and refills.
    FAST_FOR, SPEED = 20, 0.88

    def __init__(self, audio=True):
        d, k = self.FAST_FOR, self.SPEED
        ts = lambda n: f"if(lt({n}*TB,{d}),{n}*{k},{n}-{d * (1 - k):.4f}/TB)"
        sound = ["-filter_complex", f"[0:a]asplit[a][b];[a]atrim=0:{d},atempo={1 / k:.5f}[x];[b]atrim=start={d},asetpts=PTS-STARTPTS[y];"
                 "[x][y]concat=n=2:v=0:a=1[o]", "-map", "0:v:0", "-map", "[o]"] if audio else ["-map", "0:v:0"]
        self.began = 0
        self.id = secrets.token_hex(8)
        self.p = subprocess.Popen(
            [tool("ffmpeg"), "-v", "error", "-fflags", "nobuffer", "-flags", "low_delay", "-probesize", "200000", "-analyzeduration", "300000",
             "-f", "matroska", "-i", "pipe:0", *sound, "-c:v", "copy", "-bsf:v", f"setts=pts='{ts('PTS')}':dts='{ts('DTS')}'", "-c:a", "aac", "-b:a", "192k", "-ac", "2", "-ar", "48000",
             "-max_interleave_delta", "200000", "-muxdelay", "0", "-muxpreload", "0", "-flush_packets", "1",
             "-mpegts_flags", "+pat_pmt_at_frames+resend_headers", "-f", "mpegts", "pipe:1"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.cv, self.parts, self.first, self.keys = threading.Condition(), [], 0, []
        self.closed, self.last, self.joined = False, time.time(), 0
        threading.Thread(target=self.read, daemon=True).start()

    def write(self, data):
        self.last = time.time()
        self.began = self.began or self.last
        try:
            self.p.stdin.write(data)
            self.p.stdin.flush()
        except (OSError, ValueError):
            raise MediaError("Screen sharing has stopped.")

    def read(self):
        buf, pat = b"", None  # split so that every keyframe starts a new part
        while True:
            data = self.p.stdout.read1(65536)
            if not data:
                break
            buf += data
            n, cut, start, pat = len(buf) // 188 * 188, [], 0, None
            for o in range(0, n, 188):
                pid = (buf[o + 1] & 31) << 8 | buf[o + 2]
                if pid == 0:
                    pat = o
                elif buf[o + 3] & 32 and buf[o + 4] and buf[o + 5] & 64 and pid == 256 and pat is not None:
                    cut.append(pat)
            with self.cv:
                for c in cut:
                    if c > start:
                        self.parts.append(buf[start:c])
                    self.keys.append(self.first + len(self.parts))
                    start = c
                if n > start:
                    self.parts.append(buf[start:n])
                while len(self.keys) > 8:  # keep only the last few seconds
                    drop = self.keys[1] - self.first
                    del self.parts[:drop]
                    self.first += drop
                    self.keys.pop(0)
                self.cv.notify_all()
            buf = buf[n:]
        with self.cv:
            self.closed = True
            self.cv.notify_all()

    def stream(self):
        with self.cv:
            self.cv.wait_for(lambda: self.keys or self.closed, 10)
            if not self.keys:
                return
            at = self.keys[-1]
        self.joined = time.time()
        while True:
            with self.cv:
                self.cv.wait_for(lambda: self.closed or self.first + len(self.parts) > at, 10)
                if self.first + len(self.parts) <= at:
                    return
                if at < self.first:  # the TV fell behind: jump to live
                    at = self.keys[-1]
                part = self.parts[at - self.first]
                at += 1
            yield part

    def lag(self, pos):
        """Seconds between the Mac and the TV, allowing for the sped-up start."""
        d, k = self.FAST_FOR, self.SPEED
        joined = self.joined - self.began
        out = (joined * k if joined < d else joined - d * (1 - k)) + pos
        shown = out / k if out < d * k else out + d * (1 - k)
        return max(0, time.time() - self.began - shown)

    def close(self):
        self.p.kill()
        try:
            self.p.stdin.close()
        except OSError:
            pass
        self.p.wait()


def share_server(ip, tv_ip, share):
    url_path = f"/{secrets.token_hex(8)}.ts"

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_HEAD(self):
            self.do_GET(False)

        def do_GET(self, body=True):
            self.close_connection = True
            if self.client_address[0] != tv_ip or self.path != url_path:
                return self.send_error(403)
            self.send_response(200)
            for k, v in (("Content-Type", "video/mpeg"), ("Accept-Ranges", "none"), ("Connection", "close"),
                         ("transferMode.dlna.org", "Streaming"), ("contentFeatures.dlna.org", SHARE)):
                self.send_header(k, v)
            self.end_headers()
            if body:
                try:
                    for part in share.stream():
                        self.wfile.write(part)
                except OSError:
                    pass

    class S(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, *a):
            pass

    s = S((ip, 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://{ip}:{s.server_port}{url_path}"


SUB_EXT = (".srt", ".vtt", ".ass", ".ssa")
SUB_TEXT = ("subrip", "ass", "ssa", "mov_text", "webvtt", "text")
LANGS = {"fa": "Persian", "fas": "Persian", "per": "Persian", "farsi": "Persian", "persian": "Persian", "en": "English", "eng": "English",
         "english": "English", "tr": "Turkish", "tur": "Turkish", "ar": "Arabic", "ara": "Arabic", "de": "German", "ger": "German", "deu": "German",
         "fr": "French", "fre": "French", "fra": "French", "es": "Spanish", "spa": "Spanish"}


def find_subs(path, streams):
    """Subtitle files next to the video, then the text subtitles inside it."""
    folder, stem = os.path.dirname(path), os.path.splitext(os.path.basename(path))[0].lower()
    out = []
    for d in [folder] + [os.path.join(folder, n) for n in ("Subs", "subs", "Subtitles", "subtitles")]:
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            base, ext = os.path.splitext(n)
            f = os.path.join(d, n)
            if ext.lower() in SUB_EXT and not n.startswith(".") and (d != folder or base.lower().startswith(stem)) \
                    and not any(os.path.samefile(f, o["file"]) for o in out):
                tag = base[len(stem):] if base.lower().startswith(stem) else base
                lang = next((LANGS[w] for w in re.split(r"[^a-z]+", tag.lower()) if w in LANGS), "")
                out.append({"file": f, "lang": lang, "label": f"{lang or 'File'}: {n}"})
    for st in streams:
        if st.get("codec_type") == "subtitle" and st.get("codec_name") in SUB_TEXT:
            t = st.get("tags") or {}
            lang = LANGS.get(str(t.get("language", "")).lower(), t.get("language") or "")
            out.append({"index": int(st["index"]), "lang": lang, "label": " ".join(x for x in ("Inside the video:", lang or "unknown", t.get("title", "")) if x)})
    return out


def decode(raw):
    """Old Persian subtitle files are often Windows-1256 instead of UTF-8."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        t = raw.decode("cp1256", "replace")
        letters = [c for c in t if c.isalpha()]
        arabic = sum("\u0600" <= c <= "\u06ff" for c in letters)
        return t if arabic > len(letters) * 0.3 else raw.decode("cp1252", "replace")


CUE = re.compile(r"(?:(\d+):)?(\d\d):(\d\d)[,.](\d{3})\s*-->\s*(?:(\d+):)?(\d\d):(\d\d)[,.](\d{3})")


def shift_srt(text, by):
    """Return the subtitles as .srt with every cue moved `by` seconds earlier."""
    cues, cur = [], None
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        m = CUE.search(line)
        if m:
            g = [int(x or 0) for x in m.groups()]
            t = [g[i] * 3600 + g[i + 1] * 60 + g[i + 2] + g[i + 3] / 1000 - by for i in (0, 4)]
            cur = (t[0], t[1], [])
            cues.append(cur)
        elif not line.strip():
            cur = None
        elif cur:
            cur[2].append(line)

    def ts(x):
        ms = round(max(0, x) * 1000)
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"

    keep = [c for c in cues if c[1] > 0 and c[2]]
    return "".join(f"{i}\r\n{ts(a)} --> {ts(b)}\r\n" + "\r\n".join(t) + "\r\n\r\n" for i, (a, b, t) in enumerate(keep, 1))


def keyframe(path, t):
    """Copied video can only start on a keyframe: find the one the stream will really start on."""
    if t <= 0:
        return 0
    r = subprocess.run([tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-read_intervals", f"{t}%+#1",
                        "-show_entries", "packet=pts_time", "-of", "csv=p=0", path], capture_output=True, text=True, timeout=20)
    m = re.search(r"\d+(?:\.\d+)?", r.stdout)
    return float(m[0]) if m else t


def best_variant(url, tallest=1080):
    """A channel's playlist lists several qualities: take the best one up to 1080p.
    Returns the address of the picture, and of the sound when it is a separate stream."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=12) as r:
            text, base = r.read(500_000).decode(errors="replace"), r.geturl()
    except (OSError, ValueError):
        raise MediaError("This channel is not answering. Try again, or switch your VPN on or off.")
    if "#EXTM3U" not in text:
        raise MediaError("This channel is off the air right now.")
    found, sounds, lines = [], {}, text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-MEDIA") and "TYPE=AUDIO" in line:
            group, uri = re.search(r'GROUP-ID="([^"]*)"', line), re.search(r'URI="([^"]*)"', line)
            if group and uri and (group[1] not in sounds or "DEFAULT=YES" in line):
                sounds[group[1]] = urljoin(base, uri[1])
        elif line.startswith("#EXT-X-STREAM-INF"):
            size, rate = re.search(r"RESOLUTION=\d+x(\d+)", line), re.search(r"[:,]BANDWIDTH=(\d+)", line)
            group = re.search(r'[:,]AUDIO="([^"]*)"', line)
            uri = next((x.strip() for x in lines[i + 1:] if x.strip() and not x.startswith("#")), "")
            if uri:
                found.append((int(size[1]) if size else 0, int(rate[1]) if rate else 0, urljoin(base, uri), sounds.get(group[1], "") if group else ""))
    if found:
        return max([f for f in found if f[0] <= tallest + 8] or [min(found)])[2:]
    if "#EXTINF" not in text:
        raise MediaError("This channel is off the air right now.")
    return base, ""


def channel_input(url, playlist):
    """What ffmpeg should read. With separate sound, a playlist of just the two, so ffmpeg keeps them in step
    without first checking every other quality, which takes longer than the TV is willing to wait."""
    picture, sound = best_variant(url)
    if not sound:
        return ["-i", picture]
    with open(playlist, "w") as f:
        f.write(f'#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="a",DEFAULT=YES,AUTOSELECT=YES,URI="{sound}"\n'
                f'#EXT-X-STREAM-INF:BANDWIDTH=5000000,AUDIO="a"\n{picture}\n')
    return ["-protocol_whitelist", "file,http,https,tcp,tls,crypto", "-allowed_extensions", "ALL", "-f", "hls", "-i", playlist]


# Sound the TV plays as it is: ffprobe container name -> (codecs, type)
MUSIC = {"mp3": (("mp3",), "audio/mpeg"), "flac": (("flac",), "audio/flac"), "wav": (("pcm_s16le",), "audio/wav"),
         "mov,mp4,m4a,3gp,3g2,mj2": (("aac",), "audio/mp4")}


class Player:
    def __init__(self, tv):
        self.tv, self.lock = tv, threading.RLock()
        self.job, self.proc, self.srv = 0, None, None
        self.phase, self.title, self.note = "idle", "", ""
        self.share = None
        self.last_state, self.jumped, self.seek_no = "", 0, 0
        self.live, self.offset, self.total = None, 0, 0  # live: function(start) -> ffmpeg command
        self.path, self.subs, self.sub, self.sub_srv, self.music, self.channel = "", [], None, None, "", False
        self.remote = None
        self.sending = threading.Lock()
        self.queue, self.at, self.qid, self.owner = [], 0, "", ""
        self.slide, self.hold, self.key, self.resumed, self.exact, self.on_tv = 6, False, "", 0, False, ""

    def soap(self, act, args="", timeout=6):
        svc = "urn:schemas-upnp-org:service:AVTransport:1"
        body = ('<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                f'<u:{act} xmlns:u="{svc}"><InstanceID>0</InstanceID>{args}</u:{act}></s:Body></s:Envelope>')
        req = urllib.request.Request(f"http://{self.tv.ip}:9197/upnp/control/AVTransport1", body.encode(),
                                     {"Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{svc}#{act}"'})
        try:
            with direct.open(req, timeout=timeout) as r:
                return r.read().decode(errors="replace")
        except Exception as e:
            detail = e.read().decode(errors="replace") if hasattr(e, "read") else ""
            log("TV refused", act, repr(e), re.findall(r"<error(?:Code|Description)>([^<]*)", detail))
            raise MediaError(f"The TV did not accept '{act}'. If it shows a popup, press Allow.")

    def set(self, job, phase, note=""):
        with self.lock:
            if job != self.job:
                raise MediaError("cancelled")
            self.phase, self.note = phase, note

    def cancel(self, keep=False):
        with self.lock:
            self.job += 1
            self.key, self.resumed, self.exact = "", 0, False
            if not keep:
                self.queue, self.at, self.qid, self.owner, self.hold = [], 0, "", "", False
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
            self.proc = None
            if self.share:
                self.share.close()
                self.share = None
            if self.remote:
                self.remote.close()
                self.remote = None
            self.close_srv()
            self.live, self.offset, self.total = None, 0, 0
            self.path, self.subs, self.sub, self.music, self.channel = "", [], None, "", False
            self.phase, self.note, self.title = "idle", "", ""
            return self.job

    def close_srv(self):
        for srv in (self.srv, self.sub_srv):
            if srv:
                threading.Thread(target=srv.shutdown, daemon=True).start()
                srv.server_close()
        self.srv = self.sub_srv = None

    def start_share(self, audio=True):
        job = self.cancel()
        with self.lock:
            if job != self.job:
                raise MediaError("cancelled")
            sh = self.share = Share(audio)
            self.phase, self.title, self.note = "loading", "Mac screen", "Starting the screen share"
        threading.Thread(target=self.run_share, args=(job, sh), daemon=True).start()
        return sh.id

    def run_share(self, job, sh):
        try:
            with sh.cv:
                if not sh.cv.wait_for(lambda: sh.keys or sh.closed, 30) or not sh.keys:
                    raise MediaError("No picture arrived from the browser.")
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((self.tv.ip, 9))
            ip = s.getsockname()[0]
            s.close()
            srv, url = share_server(ip, self.tv.ip, sh)
            self.send(job, srv, url, "video/mpeg", SHARE, "")
            while job == self.job:
                time.sleep(1)
                if time.time() - sh.last > 12:  # the page was closed
                    log("share ended: no data from the page")
                    return self.control("stop")
        except Exception as e:
            with self.lock:
                if job == self.job:
                    self.cancel()
                    self.phase, self.title, self.note = "error", "Mac screen", str(e) if isinstance(e, MediaError) else "Screen sharing failed."

    def chunk(self, sid, data):
        sh = self.share
        if not sh or sh.id != sid:
            raise MediaError("Screen sharing has stopped.")
        sh.write(data)

    def play(self, src):
        """A web link, a file, or a folder on this Mac."""
        src = src.strip().strip("'\"")
        if re.match(r"https?://\S+$", src):
            return self.start([{"title": src, "src": src, "web": True}])
        src = os.path.expanduser(src)
        if os.path.isdir(src):
            found = [os.path.join(d, f) for d, dirs, files in os.walk(src) if not dirs.sort() for f in files]
            return self.play_files([f for f in found if kind_of(f) and not os.path.basename(f).startswith(".")])
        if not os.path.isfile(src):
            raise MediaError("Not a web link or a file on this Mac.")
        self.play_files([src])

    def play_files(self, paths):
        self.start([{"title": os.path.basename(p), "src": p} for p in in_order(paths, lambda p: p)])

    def play_remote(self, files, owner):
        """Play files that stay on a guest's device. Returns the order they will be asked for in."""
        files = [(str(f.get("name", ""))[:300], int(f.get("size") or 0), i) for i, f in enumerate(files)]
        files = in_order([f for f in files if f[1] > 0], lambda f: f[0])
        return self.start([{"title": os.path.basename(n), "remote": (n, size, i)} for n, size, i in files], owner)

    def start(self, items, owner=""):
        if len(items) > 1:
            items = [x for x in items if kind_of(x["title"])]
        if not items:
            raise MediaError("There is nothing here the TV can play.")
        songs = [x for x in items if kind_of(x["title"]) == "music"]
        pictures = [x for x in items if kind_of(x["title"]) == "picture"]
        if songs and len(pictures) > 1 and len(songs) + len(pictures) == len(items):
            items = [{"title": f"Slideshow, {len(pictures)} pictures", "pictures": pictures[:300], "songs": songs[:30]}]
        self.cancel()
        with self.lock:
            self.queue, self.at, self.qid, self.owner = items[:500], 0, secrets.token_hex(8), owner
            qid = self.qid
        self.go(0)
        return qid

    def go(self, i):
        """Play item i of the queue."""
        with self.lock:
            if not 0 <= i < len(self.queue):
                raise MediaError("That is the end of the list.")
            job = self.cancel(keep=True)
            self.at, item = i, self.queue[i]
            self.phase, self.title = "preparing", item["title"]
        threading.Thread(target=self.run, args=(job, item), daemon=True).start()

    def borrow(self, job, item):
        """Make a guest's file readable here, without copying it."""
        r = Remote(*item["remote"][:2], self.owner)
        r.index = item["remote"][2]
        url = r.serve()
        with self.lock:
            if job != self.job:
                r.close()
                raise MediaError("cancelled")
            old, self.remote = self.remote, r
        if old:
            old.close()
        return url

    def pull(self, qid, owner, index, block, data):
        """A guest's page hands in a piece of a file and asks what to send next. None: the list was replaced."""
        if qid != self.qid or owner != self.owner:
            return None
        r = self.remote
        if r:
            k = r.next(block if index == r.index else -1, data)
            if k is not None:
                return r.index, k
        time.sleep(0.4)
        return -1, -1

    def local_copy(self, job, item, n):
        if "src" in item:
            return item["src"]
        self.borrow(job, item)
        if self.remote.size > 300_000_000:
            raise MediaError("One of these files is too large for a slideshow.")
        out = f"{CACHE}/tv-{job}-get{n}{os.path.splitext(item['title'])[1].lower()}"
        with self.remote.open() as f, open(out, "wb") as o:
            while part := f.read(1 << 20):
                o.write(part)
        return out

    def slideshow(self, job, item):
        """Pictures with music: the TV plays one thing at a time, so this Mac turns them into a video while it plays."""
        total, jpgs, songs = len(item["pictures"]), [], []
        for i in range(0, total, 4):
            self.set(job, "preparing", f"Preparing pictures, {i} of {total}")
            batch = [self.local_copy(job, x, i + n) for n, x in enumerate(item["pictures"][i:i + 4])]
            with ThreadPoolExecutor(4) as ex:
                jpgs += [j for j in ex.map(lambda p: to_jpeg(p[1], f"{CACHE}/tv-{job}-pic{i + p[0]}", 1920, 1080, True), enumerate(batch)) if j]
        if not jpgs:
            raise MediaError("Could not open these pictures.")
        for n, x in enumerate(item["songs"]):
            self.set(job, "preparing", f"Preparing music, {n} of {len(item['songs'])}")
            out = f"{CACHE}/tv-{job}-song{n}.m4a"
            code, _ = self.spawn(job, [tool("ffmpeg"), "-v", "error", "-y", "-i", self.local_copy(job, x, f"s{n}"), "-map", "0:a:0", "-ac", "2", "-ar", "48000",
                                       "-c:a", "aac", "-b:a", "192k", out], lambda line: None)
            if not code:
                songs.append(out)
        if not songs:
            raise MediaError("Could not open this music.")
        each = self.slide
        music, pics = f"{CACHE}/tv-{job}-music.txt", f"{CACHE}/tv-{job}-pics.txt"
        with open(music, "w") as f:
            f.write("".join(f"file '{x}'\n" for x in songs))

        def cmd(start):
            first = min(int(start // each), len(jpgs) - 1)
            with open(pics, "w") as f:
                for j in jpgs[first:]:
                    f.write(f"file '{j}'\nduration {each - start % each if j == jpgs[first] else each}\n")
                f.write(f"file '{jpgs[-1]}'\n")
            return [tool("ffmpeg"), "-v", "error", "-f", "concat", "-safe", "0", "-i", pics, "-stream_loop", "-1", "-f", "concat", "-safe", "0", "-i", music,
                    "-map", "0:v", "-map", "1:a", "-vf", "fps=25,format=yuv420p", "-c:v", "h264_videotoolbox", "-b:v", "6M", "-g", "50",
                    "-af", f"atrim=start={start},asetpts=PTS-STARTPTS", "-c:a", "ac3", "-b:a", "256k", "-t", str(len(jpgs) * each - start), "-f", "mpegts", "pipe:1"]

        with self.lock:
            if job != self.job:
                raise MediaError("cancelled")
            self.live, self.total, self.path, self.exact = cmd, len(jpgs) * each, jpgs[0], True
        return jpgs[0]

    def follow(self, job):
        """Watch what is playing: remember the place in a film, and move on when an item ends."""
        began, seen, last, saved, ended, key = time.time(), False, 0, 0, 0, self.key
        while job == self.job:
            time.sleep(1)
            if self.phase != "casting" or self.share or self.channel:
                continue
            st = self.status()
            state, pos, dur = st.get("state"), st.get("pos") or 0, st.get("dur") or 0
            more = self.at + 1 < len(self.queue)
            if state == "PLAYING":
                if not seen:
                    seen, began = True, time.time()
                if pos:
                    last = pos
                if self.music == "image/jpeg":
                    if self.hold:
                        began = time.time()
                    elif more and time.time() - began >= self.slide:
                        return self.advance(job)
                elif key and dur >= 600 and time.time() - saved > 10 and job == self.job:
                    saved = time.time()
                    self.remember(key, pos, dur)
            ended = ended + 1 if seen and state in ("STOPPED", "NO_MEDIA_PRESENT") else 0
            if ended >= 2:
                # Stopped far from the end means someone pressed Stop or Exit on the TV: do not carry on.
                done = self.music != "image/jpeg" and (not dur or dur - last <= max(5, min(20, dur * 0.1)))
                if done and key:
                    self.remember(key, 0, 0)
                if done and more:
                    self.advance(job)
                return

    def advance(self, job):
        with self.lock:
            if job == self.job and self.at + 1 < len(self.queue):
                self.go(self.at + 1)

    def remember(self, key, pos, dur):
        """Keep the place in the last 200 films. pos 0 forgets this one."""
        with self.lock:
            places = load_places()
            places.pop(key, None)
            if 60 < pos < dur - max(120, dur * 0.04):
                places[key] = int(pos)
            os.makedirs(os.path.dirname(PLACES), mode=0o700, exist_ok=True)
            fd = os.open(PLACES + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(dict(list(places.items())[-200:]), f, ensure_ascii=False)
            os.replace(PLACES + ".new", PLACES)

    def watch(self, name, url):
        """Play a live channel."""
        job = self.cancel()
        with self.lock:
            self.phase, self.title, self.note, self.channel = "loading", name, "Opening the channel", True
        threading.Thread(target=self.run_channel, args=(job, url), daemon=True).start()

    def run_channel(self, job, url):
        try:
            os.makedirs(CACHE, exist_ok=True)
            src = channel_input(url, f"{CACHE}/tv-{job}-channel.m3u8")

            def cmd(start):
                return [tool("ffmpeg"), "-v", "error", "-rw_timeout", "15000000", *src, "-map", "0:v:0", "-map", "0:a:0?",
                        "-c", "copy", "-f", "mpegts", "-flush_packets", "1", "pipe:1"]

            # The TV gives up on a slow start, so it is only asked to play once the channel is coming in.
            p = subprocess.Popen(cmd(0), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            with self.lock:
                if job != self.job:
                    p.kill()
                    raise MediaError("cancelled")
                self.proc = p
            slow = threading.Timer(25, p.kill)
            slow.start()
            head = p.stdout.read1(188 * 1024)
            slow.cancel()
            if not head:
                p.wait()
                raise MediaError("This channel is not sending a picture right now. Try again, or switch your VPN on or off.")
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((self.tv.ip, 9))
            ip = s.getsockname()[0]
            s.close()
            srv, link = live_server(ip, self.tv.ip, cmd, 0, lambda start: None, channel=(p, head))
            self.send(job, srv, link, "video/mpeg", SHARE, "")
        except Exception as e:
            log("channel", repr(e))
            with self.lock:
                if job == self.job:
                    title = self.title
                    self.cancel()
                    self.phase, self.title, self.note = "error", title, str(e) if isinstance(e, MediaError) else "Could not open this channel."

    def run(self, job, item):
        try:
            os.makedirs(CACHE, exist_ok=True)
            for old in glob.glob(CACHE + "/tv-*"):  # only this app's earlier copies
                try:
                    os.remove(old)
                except OSError:
                    pass
            if "pictures" in item:
                return self.cast(job, self.slideshow(job, item))
            if "remote" in item:
                path, key = self.borrow(job, item), f"{item['title']}|{item['remote'][1]}"
            else:
                path, key = self.download(job, item["src"]) if item.get("web") else item["src"], item["src"]
            path = self.prepare(job, path)
            at = load_places().get(key, 0) if not self.music and self.total >= 600 else 0
            with self.lock:
                if job != self.job:
                    return
                self.key, self.resumed = "" if self.music else key, at
            self.cast(job, path, at)
        except Exception as e:
            log("play", repr(e))
            with self.lock:
                if job != self.job:
                    return
                if self.at + 1 < len(self.queue):  # skip what cannot be played
                    return self.go(self.at + 1)
                self.phase = "error"
                self.note = str(e) if isinstance(e, MediaError) else f"Could not play this file ({type(e).__name__})."

    def spawn(self, job, cmd, online):
        with self.lock:
            if job != self.job:
                raise MediaError("cancelled")
            p = self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                             text=True, errors="replace")
        tail = []
        for line in p.stdout:
            tail = (tail + [line.strip()])[-8:]
            online(line.strip())
        return p.wait(), tail

    def download(self, job, url):
        self.set(job, "downloading", "Getting the video")
        got = {}

        def line(s):
            if s.startswith("TITLE "):
                with self.lock:
                    if job == self.job:
                        self.title = s[6:]
            elif s.startswith("FILE "):
                got["f"] = s[5:]
            elif s.startswith("PCT "):
                self.set(job, "downloading", "Downloading " + s[4:].strip())

        code, tail = self.spawn(job, [
            tool("yt-dlp"), "--ignore-config", "--no-playlist", "--newline", "--ffmpeg-location", os.path.dirname(tool("ffmpeg")),
            "-f", "bv*[vcodec^=avc1][height<=1080]+ba[ext=m4a]/b[ext=mp4]/bv*[height<=1080]+ba/b", "--merge-output-format", "mp4",
            "--progress", "--progress-template", "download:PCT %(progress._percent_str)s",
            "--print", "before_dl:TITLE %(title)s", "--print", "after_move:FILE %(filepath)s", "--no-simulate",
            "-o", f"{CACHE}/tv-{job}-%(id).40s.%(ext)s", "--", url], line)
        if code or not os.path.isfile(got.get("f", "")):
            err = next((t for t in reversed(tail) if "ERROR" in t), "no video found")
            if "not a bot" in err:
                raise MediaError("YouTube is blocking downloads from this connection and wants a signed-in account. Other links and Mac files still work.")
            raise MediaError("Download failed: " + err.replace("ERROR: ", "")[:200])
        return got["f"]

    def prepare_picture(self, job, path):
        self.set(job, "preparing", "Preparing the picture")
        src, out = f"{CACHE}/tv-{job}-in{os.path.splitext(self.title)[1].lower()}", f"{CACHE}/tv-{job}-picture"
        if self.remote:
            if self.remote.size > 200_000_000:
                raise MediaError("This picture is too large.")
            with self.remote.open() as f, open(src, "wb") as o:
                while part := f.read(1 << 20):
                    o.write(part)
        else:
            src = path
        if not to_jpeg(src, out):
            raise MediaError("Could not open this picture.")
        with self.lock:
            if job != self.job:
                raise MediaError("cancelled")
            self.live, self.total, self.path, self.music = None, 0, out + ".jpg", "image/jpeg"
        return out + ".jpg"

    def prepare(self, job, path):
        if kind_of(self.remote.name if self.remote else path) == "picture":
            return self.prepare_picture(job, path)
        r = subprocess.run([tool("ffprobe"), "-v", "error", "-show_entries", "format=format_name,duration:stream=index,codec_type,codec_name,pix_fmt,channels:stream_tags=language,title:format_tags=title,artist:stream_disposition=attached_pic",
                            "-of", "json", path], capture_output=True, text=True, timeout=60)
        info = json.loads(r.stdout or "{}")
        st = info.get("streams", [])
        v = next((s for s in st if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")), None)
        a = next((s for s in st if s.get("codec_type") == "audio"), None)
        if not v:
            if not a:
                raise MediaError("This file has no video or music in it.")
            return self.prepare_music(job, path, info, a.get("codec_name"))
        vc, fmt = v.get("codec_name"), info.get("format", {}).get("format_name", "")
        vok = vc == "hevc" or (vc == "h264" and v.get("pix_fmt") in ("yuv420p", "yuvj420p"))
        aok = not a or a.get("codec_name") in ("aac", "ac3", "eac3", "mp3")
        direct_ok = vok and aok and ("mp4" in fmt or "matroska" in fmt)

        def cmd(start):
            return [tool("ffmpeg"), "-v", "error", *(["-noaccurate_seek", "-ss", f"{start:.3f}"] if start else []), "-i", path,
                    "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
                    *(["-c:v", "copy"] if vok else ["-c:v", "h264_videotoolbox", "-b:v", "8M", "-pix_fmt", "yuv420p", "-g", "50"]),
                    *(["-c:a", "copy"] if a and aok else ["-c:a", "ac3", "-b:a", "640k" if a and a.get("channels", 2) > 2 else "256k",
                                                             "-ac", "6" if a and a.get("channels", 2) >= 6 else "2"]),
                    "-f", "mpegts", "pipe:1"]

        with self.lock:
            if job != self.job:
                raise MediaError("cancelled")
            self.live, self.total = None if direct_ok else cmd, int(float(info.get("format", {}).get("duration") or 0))
            self.path, self.subs = path, [] if self.remote else find_subs(path, st)
            # Start with a Persian subtitle, or any subtitle file next to the video.
            self.sub = next((x for x in self.subs if x["lang"] == "Persian"), next((x for x in self.subs if "file" in x), None))
        return path

    def prepare_music(self, job, path, info, codec):
        fmt = info.get("format", {})
        tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
        codecs, kind = MUSIC.get(fmt.get("format_name", ""), ((), ""))
        play = path
        if codec not in codecs:  # such as Apple Lossless, Ogg or Opus: a song converts in a few seconds
            self.set(job, "preparing", "Converting the song")
            play, kind = f"{CACHE}/tv-{job}-song.mp3", "audio/mpeg"
            code, tail = self.spawn(job, [tool("ffmpeg"), "-v", "error", "-y", "-i", path, "-map", "0:a:0", "-ac", "2", "-ar", "48000", "-b:a", "320k", play], lambda x: None)
            if code:
                raise MediaError("Could not convert this song.")
        with self.lock:
            if job != self.job:
                raise MediaError("cancelled")
            if tags.get("title"):
                self.title = " - ".join(x for x in (tags.get("artist"), tags["title"]) if x)
            self.live, self.total, self.path, self.music = None, int(float(fmt.get("duration") or 0)), play, kind
        return play

    def sub_text(self, job, path, sub):
        os.makedirs(CACHE, exist_ok=True)
        src = sub.get("file") or path
        if src.lower().endswith((".srt", ".vtt")):
            with open(src, "rb") as f:
                return decode(f.read(20_000_000))
        st = os.stat(src)
        out = f"{CACHE}/sub-{hashlib.sha256(repr((src, st.st_size, st.st_mtime, sub.get('index'))).encode()).hexdigest()[:24]}.srt"
        if not os.path.exists(out):
            self.set(job, "loading", "Reading the subtitles")
            tmp = f"{CACHE}/tv-{job}-sub.srt"
            code, tail = self.spawn(job, [tool("ffmpeg"), "-v", "error", "-y", "-i", src, "-map", f"0:{sub.get('index', 0)}", "-f", "srt", tmp], lambda x: None)
            if code:
                raise MediaError("Could not read these subtitles.")
            os.replace(tmp, out)
        with open(out, "rb") as f:
            return decode(f.read())

    def recast(self, at):
        """Send the same video again from `at` seconds, with the chosen subtitles."""
        with self.lock:
            if not self.path or self.phase not in ("casting", "loading"):
                raise MediaError("Play a video first.")
            self.job += 1
            job, path = self.job, self.path
            self.phase, self.note, self.offset = "loading", "Sending to the TV", at

        def go():
            try:
                self.cast(job, path, at)
            except Exception as e:
                log("recast", repr(e))
                with self.lock:
                    if job == self.job:
                        self.phase, self.note = "error", str(e) if isinstance(e, MediaError) else "Could not continue this video."

        threading.Thread(target=go, daemon=True).start()

    def subtitle(self, which, name=""):
        """which: a number in the list, a file path, or None for off."""
        st = self.status()
        with self.lock:
            if isinstance(which, str):
                if not which.lower().endswith(SUB_EXT):
                    raise MediaError("Choose an .srt, .vtt, .ass or .ssa file.")
                self.subs.append({"file": which, "lang": "", "label": "File: " + (name or os.path.basename(which))})
                which = len(self.subs) - 1
            if which is not None and not 0 <= which < len(self.subs):
                raise ValueError("bad subtitle")
            self.sub = None if which is None else self.subs[which]
        self.recast(max(0, st.get("pos", self.offset)))

    def cast(self, job, path, at=0):
        self.set(job, "loading", "Sending to the TV")
        live, sub, base, caption, sub_srv = self.live, self.sub, at, "", None
        src = self.remote if self.remote and path.startswith("http://") else path
        with open_src(src) as f:
            mkv = f.read(4) == b"\x1aE\xdf\xa3"
        ctype = self.music or ("video/x-matroska" if mkv else "video/mp4")
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((self.tv.ip, 9))
        ip = s.getsockname()[0]
        s.close()
        if live and at:
            base = at if self.exact else keyframe(path, at)
        if sub:
            f = f"{CACHE}/tv-{job}-caption.srt"
            text = shift_srt(self.sub_text(job, path, sub), base if live else 0)
            with open(f, "w", encoding="utf-8-sig", newline="") as o:
                o.write(text)
            sub_srv, caption = file_server(ip, self.tv.ip, f, "smi/caption")
        if live:
            left = max(0, self.total - int(base))
            ctype, flags = "video/mpeg", LIVE
            size = f' duration="{left // 3600}:{left // 60 % 60:02}:{left % 60:02}.000"' if left > 0 else ""
            srv, url = live_server(ip, self.tv.ip, lambda start: live(base + start + 0.001 if base else start), left,
                                   lambda start: self.started(base + start), caption)
        else:
            flags, size = "DLNA.ORG_OP=01;DLNA.ORG_CI=0", f' size="{size_of(src)}"'
            srv, url = file_server(ip, self.tv.ip, src, ctype, caption)
        self.send(job, srv, url, ctype, flags, size, caption, sub_srv)
        if at and not live:
            resumed = self.resumed
            self.control("seek", at)
            with self.lock:
                if job == self.job:
                    self.resumed = resumed

    def send(self, *a):
        with self.sending:  # one at a time, so an older request cannot overtake a newer one
            self.send_now(*a)

    def send_now(self, job, srv, url, ctype, flags, size, caption="", sub_srv=None):
        with self.lock:
            if job != self.job:
                for x in filter(None, (srv, sub_srv)):
                    x.shutdown()
                    x.server_close()
                return
            self.close_srv()
            self.srv, self.sub_srv, title = srv, sub_srv, self.title
        if not (ctype == "image/jpeg" and self.on_tv == ctype):  # one picture can replace another directly
            self.halt()
        self.on_tv = ctype
        cap = "".join(f'<sec:{t} sec:type="srt">{caption}</sec:{t}>' for t in ("CaptionInfo", "CaptionInfoEx")) if caption else ""
        didl = ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" xmlns:dc="http://purl.org/dc/elements/1.1/" '
                'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" xmlns:sec="http://www.sec.co.kr/"><item id="1" parentID="0" restricted="1">'
                f'<dc:title>{escape(title)}</dc:title><upnp:class>object.item.{"audioItem.musicTrack" if ctype.startswith("audio/") else "imageItem.photo" if ctype == "image/jpeg" else "videoItem"}</upnp:class>'
                f'<res protocolInfo="http-get:*:{ctype}:{flags}"{size}>{url}</res>{cap}</item></DIDL-Lite>')
        for attempt in range(4):
            try:
                self.soap("SetAVTransportURI", f"<CurrentURI>{url}</CurrentURI><CurrentURIMetaData>{escape(didl)}</CurrentURIMetaData>", 40)
                break
            except MediaError:  # the TV may still be closing the previous video
                if attempt == 3:
                    raise
                time.sleep(1.5)
                self.set(job, "loading", "Sending to the TV")
        self.set(job, "loading", "Starting on the TV")
        end = time.time() + 12
        while True:
            try:
                self.soap("Play", "<Speed>1</Speed>", 20)
                break
            except MediaError:  # "Transition not available": it is still switching videos
                if time.time() > end:
                    raise
                time.sleep(0.7)
                self.set(job, "loading", "Starting on the TV")
        self.set(job, "casting")
        threading.Thread(target=self.follow, args=(job,), daemon=True).start()

    def halt(self):
        """Close the video that is on the TV now and wait until it is gone."""
        def state():
            m = re.search(r"<CurrentTransportState>([^<]*)", self.soap("GetTransportInfo", timeout=3))
            return m[1] if m else ""
        try:
            if state() in ("STOPPED", "NO_MEDIA_PRESENT"):
                return
            self.soap("Stop")
            end = time.time() + 5
            while time.time() < end and state() not in ("STOPPED", "NO_MEDIA_PRESENT"):
                time.sleep(0.2)
        except MediaError:
            pass

    def started(self, start):
        self.jumped = time.time()
        self.offset = start  # the TV counts from 0 again after each jump

    def control(self, cmd, value=None):
        log("control", cmd, "" if value is None else value, "phase", self.phase)
        if cmd in ("next", "prev", "item"):
            return self.go(self.at + 1 if cmd == "next" else self.at - 1 if cmd == "prev" else int(value))
        if self.music == "image/jpeg" and cmd in ("pause", "resume"):
            self.hold = cmd == "pause"
            return
        if cmd == "seek":
            self.resumed = 0
        if cmd == "pause":
            self.soap("Pause")
        elif cmd == "resume":
            self.soap("Play", "<Speed>1</Speed>")
        elif cmd == "seek":
            if self.phase != "casting":
                raise MediaError("The video is still loading.")
            t = int(value)
            if self.total:
                t = min(t, max(0, self.total - 10))
            if self.live and self.sub:  # the subtitles have to be shifted to match the new start
                return self.recast(t)
            target = f"<Unit>REL_TIME</Unit><Target>{t // 3600}:{t // 60 % 60:02}:{t % 60:02}</Target>"
            with self.lock:
                self.seek_no += 1
                mine, job = self.seek_no, self.job
            end = time.time() + 12
            while mine == self.seek_no and job == self.job:  # a newer jump or Stop replaces this one
                try:
                    self.soap("Seek", target, 12)
                    return
                except MediaError:  # refused while the previous jump is still loading
                    if time.time() > end:
                        raise
                    time.sleep(0.6)
        elif cmd == "stop":
            casting, job = self.phase in ("casting", "loading"), self.job
            try:
                if casting:
                    self.soap("Stop")
                elif self.queue:  # the item before this one may still be on the screen
                    self.halt()
            finally:
                with self.lock:
                    if job == self.job:  # do not cancel something started meanwhile
                        self.cancel()

    def status(self):
        sh = self.share
        out = {"phase": self.phase, "title": self.title, "note": self.note, "share": bool(sh), "music": bool(self.music), "picture": self.music == "image/jpeg",
               "qid": self.qid, "at": self.at, "count": len(self.queue), "hold": self.hold, "slide": self.slide, "resumed": self.resumed, "channel": self.channel,
               "subs": [x["label"] for x in self.subs], "sub": next((i for i, x in enumerate(self.subs) if x is self.sub), -1)}
        if self.phase == "casting":
            try:
                st = re.search(r"<CurrentTransportState>([^<]*)", self.soap("GetTransportInfo", timeout=3))
                p = self.soap("GetPositionInfo", timeout=3)
                g = lambda k: secs((re.search(f"<{k}>([^<]*)", p) or [None, ""])[1])
                state, pos, dur = st[1] if st else "", g("RelTime"), g("TrackDuration")
                if self.live:
                    # While loading, the TV reports the absolute time; afterwards it counts from the jump.
                    dur = self.total
                    fresh = time.time() - self.jumped < 5 and pos >= self.offset > 0
                    pos = self.offset if state == "TRANSITIONING" or fresh else self.offset + pos
                if state != self.last_state:
                    log("TV state", state, "at", int(pos), "of", int(dur))
                    self.last_state = state
                if sh and state == "PLAYING" and pos and sh.joined:
                    out["delay"] = round(sh.lag(pos), 1)
                out.update(state=state, pos=int(min(pos, dur) if dur else pos), dur=int(dur))
            except MediaError:
                out["state"] = "UNKNOWN"
        return out


def locate(name, size, modified, near=()):
    """Find a file dropped on the page. Browsers give its name, size and date, but not its folder."""
    nfc = lambda s: unicodedata.normalize("NFC", s)
    name = nfc(os.path.basename(name))
    if not name:
        raise MediaError("That is not a video file.")

    def same(p):
        try:
            st = os.stat(p)
        except OSError:
            return False
        return nfc(os.path.basename(p)) == name and os.path.isfile(p) and st.st_size == size and abs(st.st_mtime - modified / 1000) < 2

    for folder in near:  # files dropped together are usually in the same folder
        if same(os.path.join(folder, name)):
            return os.path.join(folder, name)
    q = name.replace("\\", "\\\\").replace('"', '\\"').replace("*", "\\*")
    try:
        out = subprocess.run(["/usr/bin/mdfind", "-0", f'kMDItemFSName == "{q}"'], capture_output=True, timeout=6).stdout
    except subprocess.TimeoutExpired:
        out = b""
    for p in out.decode(errors="replace").split("\0"):
        if p and same(p):
            return p
    end = time.time() + 8  # not in Spotlight: look in the usual places
    for root in [os.path.expanduser("~/" + d) for d in ("Downloads", "Movies", "Desktop", "Documents")] + ["/Volumes"]:
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith(".") and not os.path.ismount(os.path.join(folder, d)) or root == "/Volumes" and folder == root]
            for f in files:
                if nfc(f) == name and same(os.path.join(folder, f)):
                    return os.path.join(folder, f)
            if time.time() > end:
                break
    raise MediaError("Could not find that file on this Mac. Use 'Choose a file' instead.")


VIEWER = """<!doctype html><meta charset="utf-8"><title>Mac screen</title>
<style>html,body{margin:0;height:100%;background:#000;color:#fff;font:34px sans-serif;overflow:hidden}video{width:100vw;height:100vh;object-fit:contain;position:fixed;left:0;top:0}
#m{position:fixed;left:0;right:0;bottom:8vh;text-align:center;text-shadow:0 0 12px #000}</style>
<video id="v" autoplay playsinline></video><div id="m">Ready. Share something from your Mac.</div>
<script>
var v=document.getElementById('v'),m=document.getElementById('m'),pc=null,cur=0;
function off(){if(pc){pc.close();pc=null}v.srcObject=null;m.textContent='Ready. Share something from your Mac.'}
function send(path,o){return fetch(path,{method:'POST',body:JSON.stringify(o)})}
function sound(){if(v.srcObject){v.muted=false;v.play();m.textContent=''}}
document.onkeydown=function(e){if(e.keyCode===13)sound()};document.onclick=sound;
function start(o){off();cur=o.id;if(!window.RTCPeerConnection){m.textContent='This TV browser does not support Fast mode.';send('/answer',{id:o.id,error:'The TV browser does not support Fast mode.'});return}
 pc=new RTCPeerConnection({sdpSemantics:'unified-plan'});var p=pc,s=new MediaStream();
 p.ontrack=function(e){if(e.receiver&&'playoutDelayHint' in e.receiver)e.receiver.playoutDelayHint=0;s.addTrack(e.track);v.srcObject=s;v.muted=false;
  var q=v.play();if(q)q.then(function(){m.textContent=''}).catch(function(x){if(x.name==='NotAllowedError'){v.muted=true;v.play();m.textContent='Press OK for sound'}})};
 p.oniceconnectionstatechange=function(){if(p===pc&&p.iceConnectionState==='failed')off()};
 p.setRemoteDescription({type:'offer',sdp:o.sdp}).then(function(){return p.createAnswer()}).then(function(a){return p.setLocalDescription(a)}).then(function(){
  return new Promise(function(r){if(p.iceGatheringState==='complete')r();p.onicegatheringstatechange=function(){if(p.iceGatheringState==='complete')r()};setTimeout(r,1500)})
 }).then(function(){return send('/answer',{id:o.id,sdp:p.localDescription.sdp})}).catch(function(e){send('/answer',{id:o.id,error:String(e)})})}
function stats(){if(!pc||!pc.getStats)return Promise.resolve(null);return pc.getStats().then(function(r){var o={};r.forEach(function(x){if(x.type==='inbound-rtp'&&(x.kind||x.mediaType)==='video'){o.decoded=x.framesDecoded}
 if(x.type==='track'&&x.kind==='video'){o.decoded=x.framesDecoded;o.dropped=x.framesDropped;o.w=x.frameWidth;if(x.jitterBufferEmittedCount)o.buffer=x.jitterBufferDelay/x.jitterBufferEmittedCount}});o.playing=!v.paused&&v.readyState>2;o.muted=v.muted;return o}).catch(function(){return null})}
function poll(){stats().then(function(s){return send('/poll',{id:cur,stats:s})}).then(function(r){return r.json()}).then(function(o){if(!o.id){if(cur){cur=0;off()}}else if(o.id!==cur)start(o)}).catch(function(){}).then(function(){setTimeout(poll,1000)})}
poll();
</script>"""


class Fast:
    """Hands WebRTC messages between the dashboard and a page open in the TV's browser."""
    PORT = 8766

    def __init__(self, tv):
        self.tv, self.seen, self.offer, self.answer, self.stats, self.n, self.srv, self.ip = tv, 0, None, None, None, 0, None, ""
        self.owner = ""

    def ready(self):
        return time.time() - self.seen < 4

    def serve(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((self.tv.ip, 9))
            ip = s.getsockname()[0]
            s.close()
            if self.srv and ip == self.ip:
                return
            if self.srv:
                threading.Thread(target=self.srv.shutdown, daemon=True).start()
                self.srv.server_close()
            me, allowed = self, {self.tv.ip, os.environ.get("TV_TEST_IP")}

            class H(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, *a):
                    pass

                def out(self, code, body, kind):
                    self.send_response(code)
                    self.send_header("Content-Type", kind)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)

                def do_GET(self):
                    if self.client_address[0] not in allowed:
                        self.close_connection = True
                        return self.out(403, b"", "text/plain")
                    self.out(*((200, VIEWER.encode(), "text/html; charset=utf-8") if self.path == "/" else (404, b"", "text/plain")))

                def do_POST(self):
                    n = int(self.headers.get("Content-Length") or 0)
                    if self.client_address[0] not in allowed or not 0 <= n < 200000:
                        self.close_connection = True
                        return self.out(403, b"", "text/plain")
                    try:
                        b = json.loads(self.rfile.read(n))
                    except ValueError:
                        return self.out(400, b"", "text/plain")
                    me.seen = time.time()
                    if self.path == "/answer":
                        if b.get("sdp"):
                            b["sdp"] = re.sub(r"\b[0-9a-f-]{36}\.local\b", self.client_address[0], str(b["sdp"]))
                        me.answer = b
                    elif b.get("stats"):
                        me.stats = b["stats"]
                    self.out(200, json.dumps(me.offer or {"id": 0}).encode(), "application/json")

            class S(ThreadingHTTPServer):
                daemon_threads = True

                def handle_error(self, *a):
                    pass

            self.srv, self.ip = S((ip, self.PORT), H), ip
            threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        except OSError as e:
            self.srv = None
            log("fast mode server", e)

    def connect(self, sdp, addr="", owner=""):
        self.n += 1
        mine = self.n
        self.answer = self.stats = None
        self.owner = owner  # the guest device that is sharing, or "" for this Mac
        # Chrome hides local addresses behind random .local names, which the TV cannot look up.
        self.offer = {"id": mine, "sdp": re.sub(r"\b[0-9a-f-]{36}\.local\b", addr or self.ip, sdp)}
        end = time.time() + 8
        while time.time() < end and mine == self.n:
            a = self.answer
            if a and a.get("id") == mine:
                if a.get("sdp"):
                    return a["sdp"]
                break
            time.sleep(0.05)
        self.offer = None
        raise MediaError((self.answer or {}).get("error") or "The TV browser did not answer.")

    def stop(self):
        self.n += 1
        self.offer = self.stats = None


def choose(what="videos, songs or pictures for the TV", many=True):
    """Mac file dialog. Returns the chosen paths, or none when cancelled."""
    script = f'choose file with prompt "Choose {what}"' + (" with multiple selections allowed" if many else "")
    r = subprocess.run(["osascript", "-e", "activate", "-e", f"set picked to ({script}) as list", "-e", 'set out to ""', "-e", "repeat with f in picked",
                        "-e", "set out to out & POSIX path of f & linefeed", "-e", "end repeat", "-e", "out"], capture_output=True, text=True)
    return [x for x in r.stdout.splitlines() if x]
