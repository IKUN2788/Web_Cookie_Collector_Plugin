import os
import sys
import json
import time
import urllib.request
import urllib.parse


def build_url(path, params=None, host="127.0.0.1", port=8011):
    qs = urllib.parse.urlencode(params or {})
    base = f"http://{host}:{port}{path}"
    return f"{base}?{qs}" if qs else base


def http_get(url, timeout=5):
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        ctype = resp.headers.get("Content-Type", "")
        return data.decode("utf-8", errors="replace"), ctype, resp.status


def try_plugin(host, port, domain=None, names=None, fmt="json"):
    params = {"format": fmt}
    if domain:
        params["domain"] = domain
    if names:
        params["names"] = names
    url = build_url("/plugin", params, host, port)
    try:
        body, ctype, status = http_get(url)
        return status, ctype, body
    except Exception as e:
        return None, None, str(e)


def try_archive(host, port, domain=None, names=None, fmt="json"):
    params = {"latest": "1", "format": fmt}
    if domain:
        params["domain"] = domain
    if names:
        params["names"] = names
    url = build_url("/cookie", params, host, port)
    try:
        body, ctype, status = http_get(url)
        return status, ctype, body
    except Exception as e:
        return None, None, str(e)


def save_text(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def save_json(path, text):
    try:
        obj = json.loads(text)
        pretty = json.dumps(obj, ensure_ascii=False, indent=2)
        save_text(path, pretty)
    except Exception:
        # 如果不是标准JSON，按原文本写入以避免丢失
        save_text(path, text)


def main():
    import argparse
    parser = argparse.ArgumentParser(description="一键保存扩展采集到的Cookie到当前目录")
    parser.add_argument("--host", default="127.0.0.1", help="统一服务主机")
    parser.add_argument("--port", type=int, default=8011, help="统一服务端口")
    parser.add_argument("--domain", default=None, help="按域过滤（包含匹配）")
    parser.add_argument("--names", default=None, help="按Cookie名过滤，逗号分隔")
    parser.add_argument("--format", default="json", choices=["json", "header"], help="保存为json或header文本")
    parser.add_argument("--filename", default=None, help="保存文件名；默认根据format自动选择")
    parser.add_argument("--wait", type=int, default=0, help="等待插件推送的秒数（无则立即尝试）")
    args = parser.parse_args()

    # 目标文件名
    if args.filename:
        out_name = args.filename
    else:
        out_name = "cookie.json" if args.format == "json" else "cookie.txt"
    out_path = os.path.join(os.getcwd(), out_name)

    # 可选等待，以便插件完成首次推送
    if args.wait and args.wait > 0:
        time.sleep(args.wait)

    # 优先从 /plugin 读取；失败则回退到 /cookie?latest=1
    status, ctype, body = try_plugin(args.host, args.port, args.domain, args.names, args.format)
    if status == 200:
        if args.format == "json":
            save_json(out_path, body)
        else:
            save_text(out_path, body)
        print(f"已保存（插件推送）：{out_path}")
        return 0

    # 插件尚未推送或不可达，尝试归档
    status2, ctype2, body2 = try_archive(args.host, args.port, args.domain, args.names, args.format)
    if status2 == 200:
        if args.format == "json":
            save_json(out_path, body2)
        else:
            save_text(out_path, body2)
        print(f"已保存（归档文件）：{out_path}")
        return 0

    # 两者都失败，输出原因
    reason = body if status != 200 else body2
    print("保存失败：统一服务不可达或尚无数据。")
    if reason:
        print(str(reason))
    print("请先启动服务：python scripts/cookie_service.py --port", args.port)
    print("并确保扩展已推送（点击弹窗“一键复制”或等待自动采集）。")
    return 1


if __name__ == "__main__":
    sys.exit(main())