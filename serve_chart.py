"""本地服务：让 HTML 图表上的「自动更新」开关真的能把数据更新到最新交易日。

为什么需要它
  图表是纯静态 HTML。双击打开时浏览器里没有任何办法运行 Python，也连不上通达信，
  所以页面上的开关只有本服务在跑的时候才有意义。服务只监听 127.0.0.1，不对外。

接口
  GET  /             当前图表（每次请求都从磁盘读，更新完刷新即可见）
  GET  /api/status   最新交易日 / 行数 / 是否正在更新 / 上次成功时间 / 上次错误
  POST /api/refresh  触发一次更新。已有任务在跑就回 running；刚更新过就回 skipped

取数仍由 update_880001_data.py 完成（带 --generate，写完 raw 再重出 CSV/SVG/HTML），
本服务只负责「按需叫它跑一次」，不另开数据通道。

盘中保护
  update_880001_data.py 只追加已存在的交易日一律不动，所以盘中的未收盘点位一旦写进去
  就再也改不回来了。取数脚本里已有 15:05 收盘判定，本服务不重复实现，只在状态里
  回报「今日未收盘」，让页面显示等待而不是假装更新完成。

用法
  双击 启动图表.bat（会自己开浏览器）
  python serve_chart.py              手动起服务
  python serve_chart.py --no-open    不自动开浏览器
  python serve_chart.py --port 8793  换端口
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
GENERATOR = os.path.join(HERE, "update_880001_data.py")
REPORT = os.path.join(HERE, "a_share_marketcap_gdp_match.html")
RAW = os.path.join(HERE, "marketcap_gdp_raw.json")

HOST = "127.0.0.1"
PORT = 8792
COOLDOWN = 240          # 距上次成功不足这么多秒，refresh 直接 skipped
TIMEOUT = 900           # 单次更新的上限，超时算失败
LOG_TAIL = 4000         # 只留最后这些字符的诊断输出

_lock = threading.RLock()
STATE = {"running": False, "last_success": 0.0, "last_error": "", "log": ""}


def read_latest():
    """从 raw JSON 读最新交易日与行数；读不到返回 (None, 0)"""
    try:
        with open(RAW, encoding="utf-8") as fh:
            payload = json.load(fh)
        data = payload.get("data") or []
    except (OSError, ValueError):
        return None, 0
    if not data:
        return None, 0
    return data[-1].get("date"), len(data)


def before_close():
    """现在是工作日且还没到 15:05 —— 当天行情尚未收盘，取数脚本本轮不会写它"""
    now = datetime.now()
    if now.weekday() >= 5:
        return False
    return now.hour * 60 + now.minute < 15 * 60 + 5


def status_payload():
    latest, rows = read_latest()
    with _lock:
        running = STATE["running"]
        last = STATE["last_success"]
        err = STATE["last_error"]
    return {
        "latest": latest,
        "rows": rows,
        "running": running,
        "last_success": int(last) if last else None,
        "last_success_text": datetime.fromtimestamp(last).strftime("%H:%M") if last else "",
        "last_error": err,
        "before_close": before_close(),
        "msg": ("今日未收盘，15:05 后自动补上"
                if before_close() and latest != datetime.now().strftime("%Y-%m-%d") else ""),
        "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def run_generator():
    """跑一次 update --generate，结果写回 STATE。失败一律落到 last_error"""
    try:
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        proc = subprocess.run(
            [sys.executable, "-B", GENERATOR, "--generate"],
            cwd=HERE, capture_output=True, text=True, check=False,
            encoding="utf-8", errors="replace", timeout=TIMEOUT, env=env,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        with _lock:
            STATE["log"] = out[-LOG_TAIL:]
            if proc.returncode == 0:
                STATE["last_success"] = time.time()
                STATE["last_error"] = ""
            else:
                lines = [ln for ln in out.strip().splitlines() if ln.strip()]
                STATE["last_error"] = lines[-1] if lines else f"取数脚本退出码 {proc.returncode}"
    except subprocess.TimeoutExpired:
        with _lock:
            STATE["last_error"] = f"更新超时（{TIMEOUT} 秒）"
    except Exception as exc:          # noqa: BLE001  任何失败都要落成 last_error，不能静默
        with _lock:
            STATE["last_error"] = f"{type(exc).__name__}: {exc}"
    finally:
        with _lock:
            STATE["running"] = False


class Handler(BaseHTTPRequestHandler):
    server_version = "a-share-cap-gdp/1.0"

    def log_message(self, fmt, *args):
        # fmt % args 是 BaseHTTPRequestHandler 的调用契约，不能改成 f-string
        stamp = datetime.now().strftime("%H:%M:%S")
        sys.stdout.write(f"  [{stamp}] {fmt % args}\n")
        sys.stdout.flush()

    def _send(self, body, ctype, status=200):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(body, "application/json; charset=utf-8", status)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            try:
                with open(REPORT, "rb") as fh:
                    body = fh.read()
            except OSError as exc:
                self._send((f"图表还没生成：{exc}\n先跑一次 python update_880001_data.py --generate").encode(),
                           "text/plain; charset=utf-8", 503)
                return
            self._send(body, "text/html; charset=utf-8")
        elif path == "/api/status":
            self._json(status_payload())
        elif path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
        else:
            self._send(b"not found", "text/plain; charset=utf-8", 404)

    def do_POST(self):
        if urlsplit(self.path).path != "/api/refresh":
            self._send(b"not found", "text/plain; charset=utf-8", 404)
            return
        with _lock:
            if STATE["running"]:
                payload = status_payload()
                payload["status"] = "running"
                self._json(payload, 202)
                return
            if time.time() - STATE["last_success"] < COOLDOWN:
                payload = status_payload()
                payload["status"] = "skipped"
                self._json(payload)
                return
            STATE["running"] = True
            STATE["last_error"] = ""
        threading.Thread(target=run_generator, daemon=True).start()
        payload = status_payload()
        payload["status"] = "started"
        self._json(payload, 202)


def port_in_use(host, port, timeout=0.4):
    """探测端口是否已有服务在听（Windows 上 SO_REUSEADDR 不可靠）"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


class ReusableHTTPServer(HTTPServer):
    # Windows 下 SO_REUSEADDR 允许重复绑定同一端口，关掉以免两个实例互抢
    allow_reuse_address = (os.name != "nt")


def main():
    parser = argparse.ArgumentParser(description="A股总市值与GDP匹配图 · 本地服务")
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--port", type=int, default=PORT, help=f"监听端口，默认 {PORT}")
    args = parser.parse_args()

    url = f"http://{HOST}:{args.port}"
    latest, rows = read_latest()

    print("=" * 55)
    print("  A股总市值与GDP匹配图 · 本地服务")
    print("=" * 55)
    print(f"\n  地址: {url}")
    print(f"  数据: {latest or '—'}{f'（{rows} 个交易日）' if rows else ''}")
    print("  更新: 页面上的「自动更新」开关，或直接 POST /api/refresh")

    if port_in_use(HOST, args.port):
        print(f"\n  端口 {args.port} 已有实例在运行，直接打开浏览器。")
        webbrowser.open(url)
        time.sleep(1.5)
        return 0

    try:
        server = ReusableHTTPServer((HOST, args.port), Handler)
    except OSError as exc:
        print(f"\n  启动失败: {exc}")
        return 1

    print("\n  浏览器即将自动打开；关闭窗口或按 Ctrl+C 停止服务")
    print("-" * 55)
    if not args.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  已停止。")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
