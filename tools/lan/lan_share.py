#!/usr/bin/env python3
"""區域網路檔傳:在電腦執行,同一個 Wi-Fi 的手機/平板/電腦用瀏覽器互傳檔案。

用法:python lan_share.py [--dir 資料夾] [--port 8000] [--pin 自訂PIN]
只用標準函式庫。檔案不經過網際網路;傳輸為 HTTP 未加密,請只在信任的網路使用。
"""
import argparse
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

CHUNK = 1024 * 1024
SPEED_BYTES = 50 * CHUNK
MAX_FAILS, LOCK_SECONDS = 5, 60
PART = ".lanpart-"

STYLE = """<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>區網檔傳</title>
<style>:root{color-scheme:light dark}body{font:16px/1.5 system-ui,sans-serif;max-width:640px;
margin:auto;padding:20px}button,input{font:inherit;padding:10px 14px}
li{padding:10px 0;border-bottom:1px solid #8884;overflow-wrap:anywhere}ul{list-style:none;padding:0}
small{opacity:.7}progress{width:100%%}#drop{border:2px dashed #888;border-radius:10px;padding:20px}
</style><h1>區網檔傳</h1>"""

LOGIN = STYLE + """<form method="post" action="/login"><p>輸入電腦畫面上顯示的 PIN</p>
<input name="pin" aria-label="PIN" inputmode="numeric" autocomplete="off" autofocus required>
<button>進入</button><p role="alert">%s</p></form>"""

PAGE = STYLE.replace("%%", "%") + """<div id="drop"><label>選擇檔案上傳(電腦可直接拖放)<br>
<input type="file" id="pick" multiple></label></div><div id="up" aria-live="polite"></div>
<h2>檔案</h2><ul id="list"></ul>
<h2>Wi-Fi 測速</h2><p><button id="speed">測試這台裝置到電腦的速度</button> <span id="res"></span></p>
<script>
const $=id=>document.getElementById(id);
const size=n=>{let i=0;while(n>=1024&&i<4){n/=1024;i++}return n.toFixed(i?1:0)+' '+['B','KB','MB','GB','TB'][i]};
async function load(){
  const r=await fetch('/api/files');if(r.status==401)return location.reload();
  const files=await r.json();$('list').replaceChildren(...files.map(f=>{
    const li=document.createElement('li'),a=document.createElement('a'),s=document.createElement('small');
    a.href='/files/'+encodeURIComponent(f.name);a.textContent=f.name;a.download=f.name;
    s.textContent=' '+size(f.size);li.append(a,s);return li}));
  if(!files.length)$('list').textContent='還沒有檔案';
}
function send(file){return new Promise(done=>{
  const p=document.createElement('p'),t=document.createElement('span'),b=document.createElement('progress');
  b.max=1;b.value=0;t.textContent=file.name;p.append(t,b);$('up').append(p);
  const x=new XMLHttpRequest(),t0=performance.now();x.open('PUT','/upload?name='+encodeURIComponent(file.name));
  x.upload.onprogress=e=>{const s=(performance.now()-t0)/1000;b.value=e.total?e.loaded/e.total:1;
    t.textContent=file.name+' '+size(e.loaded/s)+'/s'};
  x.onload=()=>{t.textContent=(x.status==201?'完成:':'失敗('+x.status+'):')+file.name;b.remove();done()};
  x.onerror=()=>{t.textContent='連線中斷:'+file.name;b.remove();done()};x.send(file)})}
let queue=Promise.resolve();
const add=fs=>{for(const f of [...fs])queue=queue.then(()=>send(f)).then(load)};
$('pick').onchange=e=>{add(e.target.files);e.target.value=''};
ondragover=e=>e.preventDefault();ondrop=e=>{e.preventDefault();add(e.dataTransfer.files)};
$('speed').onclick=async()=>{const r=$('res');$('speed').disabled=true;try{
  r.textContent='下載測試中…';let t=performance.now();
  const b=await(await fetch('/speed',{cache:'no-store'})).blob();
  const down=b.size*8/(performance.now()-t)/1000;r.textContent='上傳測試中…';t=performance.now();
  await fetch('/speed',{method:'PUT',body:b});const up=b.size*8/(performance.now()-t)/1000;
  r.textContent='下載 '+down.toFixed(0)+' Mbps/上傳 '+up.toFixed(0)+' Mbps';
}catch(e){r.textContent='測試失敗'}finally{$('speed').disabled=false}};
load();
</script>"""


def safe_name(name):
    """去掉路徑與 Windows 不允許的字元,回傳可安全存檔的檔名。"""
    name = re.split(r"[/\\]", name)[-1]
    name = re.sub(r'[\x00-\x1f\x7f<>:"|?*]', "_", name).strip(" .")
    stem, ext = os.path.splitext(name)
    if re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)", stem.split(".")[0], re.I):
        stem = "_" + stem
    while len((stem + ext).encode()) > 200:
        if stem:
            stem = stem[:-1]
        else:
            ext = ext[:-1]
    return stem + ext or "file"


def parse_range(value, size):
    """回傳 (start, end);None 表示傳整個檔案;False 表示範圍無效。"""
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", value or "")
    if not m or not (m.group(1) or m.group(2)):
        return None
    if m.group(1):
        start = int(m.group(1))
        end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
    else:
        start, end = max(0, size - int(m.group(2))), size - 1
    return (start, end) if start <= end else False


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, root, pin):
        super().__init__(addr, Handler)
        self.root, self.pin = Path(root).resolve(), pin
        self.token = secrets.token_urlsafe(32)
        self.fails, self.lock = {}, threading.Lock()


class Handler(BaseHTTPRequestHandler):
    timeout = 60

    def reply(self, code, body=b"", ctype="text/html; charset=utf-8", headers=()):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def local_only(self):
        if ipaddress.ip_address(self.client_address[0]).is_private:
            return True
        self.reply(403, "僅限區域網路")
        return False

    def authed(self):
        try:
            c = SimpleCookie(self.headers.get("Cookie", "")).get("lanshare")
        except CookieError:
            c = None
        return bool(c) and hmac.compare_digest(c.value.encode(), self.server.token.encode())

    def length(self):
        v = self.headers.get("Content-Length", "")
        return int(v) if v.isascii() and v.isdigit() else None

    def do_GET(self):
        if not self.local_only():
            return
        path = urlsplit(self.path).path
        if not self.authed():
            return self.reply(200 if path == "/" else 401, LOGIN % "")
        if path == "/":
            self.reply(200, PAGE)
        elif path == "/api/files":
            files = []
            for p in self.server.root.iterdir():
                try:
                    if p.is_file() and not p.is_symlink() and not p.name.startswith("."):
                        st = p.stat()
                        files.append((st.st_mtime, {"name": p.name, "size": st.st_size}))
                except OSError:
                    pass
            files.sort(key=lambda f: f[0], reverse=True)
            self.reply(200, json.dumps([f for _, f in files]), "application/json")
        elif path == "/speed":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(SPEED_BYTES))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            block = os.urandom(CHUNK)
            for _ in range(SPEED_BYTES // CHUNK):
                self.wfile.write(block)
        elif path.startswith("/files/"):
            self.send_file(unquote(path[len("/files/"):]))
        else:
            self.reply(404, "找不到")

    def send_file(self, name):
        p = self.server.root / name
        if (re.search(r'[/\\:\x00]', name) or name.startswith(".") or not name
                or p.is_symlink() or not p.is_file()):
            return self.reply(404, "找不到檔案")
        with p.open("rb") as f:
            size = os.fstat(f.fileno()).st_size
            rng = parse_range(self.headers.get("Range"), size)
            if rng is False:
                return self.reply(416, headers=[("Content-Range", f"bytes */{size}")])
            start, end = rng or (0, size - 1)
            left = end - start + 1
            self.send_response(206 if rng else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(left))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Disposition",
                             "attachment; filename*=UTF-8''" + quote(name, safe=""))
            if rng:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            f.seek(start)
            while left:
                data = f.read(min(CHUNK, left))
                if not data:
                    break
                self.wfile.write(data)
                left -= len(data)

    def do_POST(self):
        if not self.local_only():
            return
        n = self.length()
        if self.path != "/login" or n is None or n > 1000:
            return self.reply(400, "無效的請求")
        pin = parse_qs(self.rfile.read(n).decode("utf-8", "replace")).get("pin", [""])[0].strip()
        ip, now, srv = self.client_address[0], time.monotonic(), self.server
        with srv.lock:
            count, since = srv.fails.get(ip, (0, now))
            if now - since > LOCK_SECONDS:
                count = 0
            blocked = count >= MAX_FAILS
            ok = not blocked and hmac.compare_digest(pin.encode(), srv.pin.encode())
            if ok:
                srv.fails.pop(ip, None)
            elif not blocked:
                srv.fails[ip] = (count + 1, now)
        if blocked:
            return self.reply(429, LOGIN % "錯誤次數過多,請 1 分鐘後再試")
        if not ok:
            return self.reply(401, LOGIN % "PIN 不正確")
        self.reply(303, headers=[("Location", "/"), (
            "Set-Cookie", f"lanshare={srv.token}; HttpOnly; SameSite=Strict; Path=/")])

    def do_PUT(self):
        if not self.local_only():
            return
        self.close_connection = True
        if not self.authed():
            return self.reply(401, "請先登入")
        url, n = urlsplit(self.path), self.length()
        if n is None:
            return self.reply(411, "缺少檔案長度")
        if url.path == "/speed":
            if n > SPEED_BYTES:
                return self.reply(413)
            self.copy_body(n, None)
            return self.reply(204)
        if url.path != "/upload":
            return self.reply(404)
        if n > shutil.disk_usage(self.server.root).free - 100 * CHUNK:
            return self.reply(507, "電腦磁碟空間不足")
        name = safe_name(parse_qs(url.query).get("name", [""])[0])
        # 先寫暫存檔,完整收到才改名;中斷時不會留下壞檔
        fd, tmp = tempfile.mkstemp(prefix=PART, dir=self.server.root)
        try:
            with os.fdopen(fd, "wb") as f:
                complete = self.copy_body(n, f)
            if not complete:
                return
            with self.server.lock:
                dest, i = self.server.root / name, 1
                stem, ext = os.path.splitext(name)
                while os.path.lexists(dest):
                    dest, i = self.server.root / f"{stem} ({i}){ext}", i + 1
                os.rename(tmp, dest)
            if os.name != "nt":
                os.chmod(dest, 0o644)
            print(f"已收到 {dest.name}({n:,} bytes)來自 {self.client_address[0]}", flush=True)
            self.reply(201, json.dumps({"name": dest.name}), "application/json")
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def copy_body(self, n, out):
        while n:
            data = self.rfile.read(min(CHUNK, n))
            if not data:
                return False
            if out:
                out.write(data)
            n -= len(data)
        return True

    def handle(self):
        try:
            super().handle()
        except (ConnectionError, TimeoutError, socket.timeout):
            pass

    def log_message(self, *args):
        pass


def lan_ips():
    ips = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # UDP connect 不會送出封包,只用來選網卡
            ips.append(s.getsockname()[0])
        except OSError:
            pass
    try:
        ips += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    return [ip for ip in dict.fromkeys(ips) if not ip.startswith("127.")]


def main():
    ap = argparse.ArgumentParser(description="區域網路檔傳")
    ap.add_argument("--dir", default=str(Path.home() / "LAN-Share"), help="共享資料夾")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--pin", help="自訂 PIN(至少 6 碼;預設每次隨機)")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    if args.pin is not None and len(args.pin) < 6:
        ap.error("PIN 至少要 6 碼")
    pin = args.pin or f"{secrets.randbelow(10**6):06d}"
    root = Path(args.dir).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    try:
        server = Server(("0.0.0.0", args.port), root, pin)
    except OSError as e:
        sys.exit(f"無法使用連接埠 {args.port}({e}),請改用 --port 8001")
    print(f"共享資料夾:{root}\nPIN:{pin}\n在同一個 Wi-Fi 的裝置用瀏覽器開啟:")
    for ip in lan_ips() or ["<這台電腦的區網 IP>"]:
        print(f"  http://{ip}:{args.port}")
    print("連不上時:允許防火牆的「私人網路」存取,並確認裝置不在訪客 Wi-Fi。\n按 Ctrl+C 結束", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
