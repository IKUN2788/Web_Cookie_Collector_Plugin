import os
import sys
import json
import argparse
import http.server
import urllib.parse
from datetime import datetime

try:
    from playwright.sync_api import sync_playwright
except Exception:
    sync_playwright = None


# ---------- Common utils ----------
def project_root():
    return os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


def default_cookie_path():
    return os.path.join(project_root(), "cookie.json")


def filter_cookies(cookies, domain=None, names=None):
    res = cookies or []
    if domain:
        res = [c for c in res if domain in (c.get("domain") or "")]
    if names:
        name_set = set(names)
        res = [c for c in res if c.get("name") in name_set]
    return res


def to_header(cookies):
    return "; ".join([f"{c.get('name')}={c.get('value')}" for c in cookies])


# ---------- Archive reading ----------
def load_archive(path):
    if not os.path.exists(path):
        return None, f"file not found: {path}"
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data, None
    except Exception as e:
        return None, f"read error: {e}"


# ---------- Playwright live collection ----------
def resolve_user_data_dir(browser, profile):
    local = os.environ.get("LOCALAPPDATA", os.path.expanduser("~\\AppData\\Local"))
    if browser == "chrome":
        base = os.path.join(local, "Google", "Chrome", "User Data")
    elif browser == "edge":
        base = os.path.join(local, "Microsoft", "Edge", "User Data")
    else:
        raise ValueError("browser must be 'chrome' or 'edge'")
    return os.path.join(base, profile)


def launch_persistent_context(p, browser, profile, user_data_dir, headless):
    channel = "chrome" if browser == "chrome" else "msedge"
    udd = user_data_dir or resolve_user_data_dir(browser, profile)
    try:
        return p.chromium.launch_persistent_context(user_data_dir=udd, channel=channel, headless=headless)
    except Exception as e:
        other = "edge" if browser == "chrome" else "chrome"
        other_channel = "msedge" if other == "edge" else "chrome"
        try:
            return p.chromium.launch_persistent_context(
                user_data_dir=resolve_user_data_dir(other, profile),
                channel=other_channel,
                headless=headless,
            )
        except Exception:
            raise e


def live_collect(url, browser, profile, user_data_dir, domain, names, headless):
    if not sync_playwright:
        return {"error": "playwright is not installed. pip install playwright"}
    with sync_playwright() as p:
        try:
            context = launch_persistent_context(p, browser, profile, user_data_dir, headless)
        except Exception as e:
            return {"error": f"启动持久化上下文失败：{e}"}

        page = context.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=20000)
        except Exception as e:
            try:
                context.close()
            except Exception:
                pass
            return {"error": f"访问URL失败: {url}, {e}"}

        raw = context.cookies([url])
        try:
            context.close()
        except Exception:
            pass

        cookies = [
            {
                "name": c.get("name"),
                "value": c.get("value"),
                "domain": c.get("domain"),
                "path": c.get("path"),
                "secure": c.get("secure"),
                "httpOnly": c.get("httpOnly"),
                "sameSite": c.get("sameSite"),
                "expires": c.get("expires"),
            }
            for c in raw
        ]

        cookies = filter_cookies(cookies, domain, names)
        return {"cookies": cookies, "fetched_at": datetime.now().isoformat(timespec="seconds")}


# ---------- HTTP Handler ----------
LAST_PAYLOAD = None  # 最近一次扩展推送的数据


class CookieServiceHandler(http.server.BaseHTTPRequestHandler):
    def _send_cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def do_OPTIONS(self):
        self.send_response(200)
        self._send_cors()
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/health":
            self.handle_health(parsed)
            return
        if parsed.path == "/cookies":
            self.handle_live(parsed)
            return
        if parsed.path == "/cookie":
            self.handle_archive(parsed)
            return
        if parsed.path == "/plugin":
            self.handle_plugin(parsed)
            return

        self.send_response(404)
        self._send_cors()
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Not Found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/ingest":
            length = int(self.headers.get('Content-Length', '0') or '0')
            body = self.rfile.read(length) if length > 0 else b""
            try:
                payload = json.loads(body.decode('utf-8') or '{}')
            except Exception as e:
                self.send_response(400)
                self._send_cors()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({"error": f"invalid json: {e}"}).encode("utf-8"))
                return

            global LAST_PAYLOAD
            LAST_PAYLOAD = payload
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True}).encode("utf-8"))
            return

        self.send_response(404)
        self._send_cors()
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Not Found")

    def handle_live(self, parsed):
        qs = urllib.parse.parse_qs(parsed.query)
        url = qs.get("url", [None])[0]
        if not url:
            self.send_response(400)
            self._send_cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"error": "url is required"}).encode("utf-8"))
            return

        browser = qs.get("browser", ["chrome"])[0]
        profile = qs.get("profile", ["Default"])[0]
        user_data_dir = qs.get("user_data_dir", [None])[0]
        domain = qs.get("domain", [None])[0]
        names = qs.get("names", [None])[0]
        names = names.split(",") if names else None
        headless = (qs.get("headless", ["0"])[0] in ("1", "true", "True")) or ("headless" in qs)
        fmt = qs.get("format", ["json"])[0]  # json | header

        result = live_collect(url, browser, profile, user_data_dir, domain, names, headless)

        if "error" in result:
            self.send_response(500)
            self._send_cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps(result).encode("utf-8"))
            return

        cookies_filtered = result.get("cookies") or []
        if fmt == "header":
            text = to_header(cookies_filtered)
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(text.encode("utf-8"))
            return

        self.send_response(200)
        self._send_cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8"))

    def handle_archive(self, parsed):
        qs = urllib.parse.parse_qs(parsed.query)
        path = qs.get("path", [default_cookie_path()])[0]
        latest = qs.get("latest", ["1"])[0] == "1"
        domain = qs.get("domain", [None])[0]
        names = qs.get("names", [None])[0]
        names = names.split(",") if names else None
        fmt = qs.get("format", ["json"])[0]

        archive, err = load_archive(path)
        if err:
            # 如果文件不存在，但有扩展最近推送的内存数据，返回它（latest-only）
            if LAST_PAYLOAD:
                cookies_list = (LAST_PAYLOAD or {}).get("cookies") or []
                cookies_filtered = filter_cookies(cookies_list, domain, names)
                if fmt == "header":
                    text = to_header(cookies_filtered)
                    self.send_response(200)
                    self._send_cors()
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(text.encode("utf-8"))
                    return
                payload = dict(LAST_PAYLOAD)
                payload["cookies"] = cookies_filtered
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
                return
            else:
                self.send_response(404)
                self._send_cors()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({"error": err, "path": path}).encode("utf-8"))
                return

        cookies_list = []
        if isinstance(archive, dict) and "records" in archive:
            records = archive.get("records") or []
            if not records:
                payload = {"error": "empty archive"}
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
                return
            record = records[-1] if latest else records
            if latest:
                data = record.get("data") or {}
                cookies_list = data.get("cookies") or []
                payload = data
            else:
                payload = archive
                if fmt == "header" and records:
                    cookies_list = (records[-1].get("data") or {}).get("cookies") or []
        else:
            cookies_list = (archive or {}).get("cookies") or []
            payload = archive

        cookies_filtered = filter_cookies(cookies_list, domain, names)

        if fmt == "header":
            text = to_header(cookies_filtered)
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(text.encode("utf-8"))
            return

        if latest and isinstance(payload, dict):
            payload = dict(payload)
            payload["cookies"] = cookies_filtered

        self.send_response(200)
        self._send_cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))

    def handle_health(self, parsed):
        info = {
            "ok": True,
            "server": {
                "host": getattr(self.server, "server_address", (None, None))[0],
                "port": getattr(self.server, "server_address", (None, None))[1],
            },
            "ingest": bool(LAST_PAYLOAD),
        }
        if LAST_PAYLOAD:
            try:
                cookies = (LAST_PAYLOAD or {}).get("cookies") or []
                info["plugin"] = {
                    "timestamp": (LAST_PAYLOAD or {}).get("timestamp"),
                    "origin": ((LAST_PAYLOAD or {}).get("site") or {}).get("origin"),
                    "cookie_count": len(cookies),
                }
            except Exception:
                pass
        self.send_response(200)
        self._send_cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(json.dumps(info, ensure_ascii=False, indent=2).encode("utf-8"))

    def handle_plugin(self, parsed):
        qs = urllib.parse.parse_qs(parsed.query)
        domain = qs.get("domain", [None])[0]
        names = qs.get("names", [None])[0]
        names = names.split(",") if names else None
        fmt = qs.get("format", ["json"])[0]

        if not LAST_PAYLOAD:
            self.send_response(404)
            self._send_cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"error": "no plugin payload yet"}).encode("utf-8"))
            return

        cookies_list = (LAST_PAYLOAD or {}).get("cookies") or []
        cookies_filtered = filter_cookies(cookies_list, domain, names)
        if fmt == "header":
            text = to_header(cookies_filtered)
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(text.encode("utf-8"))
            return

        payload = dict(LAST_PAYLOAD)
        payload["cookies"] = cookies_filtered
        self.send_response(200)
        self._send_cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description="统一Cookie服务：/cookies 实时采集；/cookie 读取归档")
    parser.add_argument("--host", default="127.0.0.1", help="服务器绑定地址")
    parser.add_argument("--port", type=int, default=8011, help="服务器监听端口")
    args = parser.parse_args()

    with http.server.ThreadingHTTPServer((args.host, args.port), CookieServiceHandler) as httpd:
        # 仅用于提示，ThreadingHTTPServer默认继承了允许复用的行为
        print(f"Cookie Service 运行中: http://{args.host}:{args.port}")
        print("GET /cookies?url=... [&format=header|json] [&domain=...] [&names=...] [&browser=chrome|edge] [&profile=Default] [&user_data_dir=...] [&headless=1]")
        print("GET /cookie?latest=1 [&format=header|json] [&domain=...] [&names=...] [&path=...]")
        print("GET /health")
        print("GET /plugin [&format=header|json] [&domain=...] [&names=...]")
        print("POST /ingest  (body: JSON) ← 扩展后台推送")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n服务器已停止")


if __name__ == "__main__":
    main()