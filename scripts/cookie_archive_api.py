import os
import json
import argparse
import http.server
import socketserver
import urllib.parse


def project_root():
    return os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


def default_cookie_path():
    # 默认使用项目根目录下的 cookie.json（扩展后台每分钟写入）
    return os.path.join(project_root(), "cookie.json")


def filter_cookies(cookies, domain=None, names=None):
    res = cookies
    if domain:
        res = [c for c in res if domain in (c.get("domain") or "")]
    if names:
        name_set = set(names)
        res = [c for c in res if c.get("name") in name_set]
    return res


def to_header(cookies):
    return "; ".join([f"{c.get('name')}={c.get('value')}" for c in cookies])


def load_archive(path):
    if not os.path.exists(path):
        return None, f"file not found: {path}"
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data, None
    except Exception as e:
        return None, f"read error: {e}"


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/cookie":
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Not Found")
            return

        qs = urllib.parse.parse_qs(parsed.query)
        # 文件路径，默认项目根目录 cookie.json
        path = qs.get("path", [default_cookie_path()])[0]
        latest = qs.get("latest", ["1"])[0] == "1"  # 默认返回最新记录
        domain = qs.get("domain", [None])[0]
        names = qs.get("names", [None])[0]
        names = names.split(",") if names else None
        fmt = qs.get("format", ["json"])[0]  # json | header

        archive, err = load_archive(path)
        if err:
            self.send_response(404)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"error": err, "path": path}).encode("utf-8"))
            return

        # 兼容两种结构：
        # 1) { records: [{time, data}, ...] }
        # 2) 直接导出的单次结构 { cookies: [...], tokens: {...}, ... }
        cookies_list = []
        if isinstance(archive, dict) and "records" in archive:
            records = archive.get("records") or []
            if not records:
                result = {"error": "empty archive"}
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8"))
                return
            record = records[-1] if latest else records
            if latest:
                data = record.get("data") or {}
                cookies_list = data.get("cookies") or []
                payload = data
            else:
                payload = archive
                # 若返回全部记录，且需 header，仅从最后一条构建
                if fmt == "header" and records:
                    cookies_list = (records[-1].get("data") or {}).get("cookies") or []
        else:
            # 单次结构
            cookies_list = (archive or {}).get("cookies") or []
            payload = archive

        cookies_filtered = filter_cookies(cookies_list, domain, names)

        if fmt == "header":
            text = to_header(cookies_filtered)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(text.encode("utf-8"))
            return

        # JSON 输出：若 latest，则把过滤后的 cookies 写回 payload
        if latest and isinstance(payload, dict):
            payload = dict(payload)
            payload["cookies"] = cookies_filtered

        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description="本地API：读取扩展写入的 cookie.json")
    parser.add_argument("--host", default="127.0.0.1", help="服务器绑定地址")
    parser.add_argument("--port", type=int, default=8010, help="服务器监听端口")
    parser.add_argument("--path", default=default_cookie_path(), help="cookie.json 路径")
    args = parser.parse_args()

    class ThreadingHTTPServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True

    # 将路径放到处理器的属性中便于访问
    Handler.default_path = args.path

    with ThreadingHTTPServer((args.host, args.port), Handler) as httpd:
        print(f"Cookie Archive API 运行中: http://{args.host}:{args.port}")
        print("GET /cookie?latest=1&format=json")
        print(f"文件路径: {args.path}")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n服务器已停止")


if __name__ == "__main__":
    main()