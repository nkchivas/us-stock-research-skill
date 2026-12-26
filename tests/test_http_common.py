#!/usr/bin/env python3
"""http_common 的本地回环测试。

用 http.server 在 127.0.0.1:0 起线程化测试服务器打桩各状态码序列，
绝不发真实外网请求。退避等待通过 mock 掉 time.sleep 验证时长，
抖动通过 mock 掉 random.uniform 归零来精确断言。
"""

from __future__ import annotations

import datetime as dt
import pathlib
import sys
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

# http_common 与各 fetch 脚本同目录；tests/ 不是包，手动把 scripts 目录加入 sys.path
_SCRIPTS_DIR = str(
    pathlib.Path(__file__).resolve().parents[1]
    / "skills" / "us-stock-research" / "scripts"
)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import http_common  # noqa: E402


class _ScriptedHandler(BaseHTTPRequestHandler):
    """按 server.plan 列表依次响应；plan 项:
    ("respond", status, headers_dict, body_str)
    ("sleep", seconds)            —— 延迟后返回 200，用于超时/并发测试
    ("echo",)                     —— 200，body 回显请求的 User-Agent
    """

    def do_GET(self) -> None:  # noqa: N802 (http.server 约定命名)
        server = self.server  # type: ignore[assignment]
        try:
            with server.state_lock:
                server.request_count += 1
            item = server.next_plan_item()
            if item is None:
                self._respond(500, {}, b"no plan item")
                return
            kind = item[0]
            if kind == "respond":
                _, status, headers, body = item
                payload = body.encode("utf-8") if isinstance(body, str) else body
                self._respond(status, headers, payload)
            elif kind == "sleep":
                _, seconds = item
                with server.state_lock:
                    server.active += 1
                    server.max_active = max(server.max_active, server.active)
                try:
                    # 用 Event.wait 而非 time.sleep：测试会 mock time.sleep 验证退避，
                    # Event.wait 不受该 mock 影响
                    threading.Event().wait(seconds)
                finally:
                    with server.state_lock:
                        server.active -= 1
                self._respond(200, {}, b"late")
            elif kind == "echo":
                ua = self.headers.get("User-Agent", "")
                self._respond(200, {"X-Test-Echo": "1"}, ua.encode("utf-8"))
            else:
                self._respond(500, {}, f"unknown plan kind {kind!r}".encode("utf-8"))
        except OSError:
            # 客户端超时后断开，wfile.write 可能抛 BrokenPipe/ConnectionReset
            pass

    def _respond(self, status: int, headers: dict, body: bytes) -> None:
        self.send_response(status)
        for key, val in headers.items():
            self.send_header(key, val)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


def _start_server(plan: list) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _ScriptedHandler)
    httpd.plan = list(plan)  # type: ignore[attr-defined]
    httpd.plan_lock = threading.Lock()  # type: ignore[attr-defined]
    httpd.request_count = 0  # type: ignore[attr-defined]
    httpd.state_lock = threading.Lock()  # type: ignore[attr-defined]
    httpd.active = 0  # type: ignore[attr-defined]
    httpd.max_active = 0  # type: ignore[attr-defined]

    def next_plan_item():
        with httpd.plan_lock:  # type: ignore[attr-defined]
            return httpd.plan.pop(0) if httpd.plan else None  # type: ignore[attr-defined]

    httpd.next_plan_item = next_plan_item  # type: ignore[attr-defined]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


class HttpCommonServerTest(unittest.TestCase):
    """基于本地回环服务器的端到端行为测试。"""

    def setUp(self) -> None:
        self._servers: list[ThreadingHTTPServer] = []

    def tearDown(self) -> None:
        for httpd in self._servers:
            httpd.shutdown()
            httpd.server_close()

    def _server(self, plan: list) -> ThreadingHTTPServer:
        httpd = _start_server(plan)
        self._servers.append(httpd)
        return httpd

    @staticmethod
    def _url(httpd: ThreadingHTTPServer, path: str = "/x") -> str:
        host, port = httpd.server_address
        return f"http://{host}:{port}{path}"

    def test_200_passthrough(self) -> None:
        httpd = self._server([("respond", 200, {"X-Foo": "bar"}, "hello")])
        text, headers = http_common.fetch_text(self._url(httpd), retries=0)
        self.assertEqual(text, "hello")
        self.assertEqual(headers.get("X-Foo"), "bar")
        self.assertEqual(httpd.request_count, 1)  # type: ignore[attr-defined]

    def test_default_headers_and_ua_override(self) -> None:
        httpd = self._server([("echo",), ("echo",)])
        url = self._url(httpd)
        # 默认 UA
        text, _ = http_common.fetch_text(url, retries=0)
        self.assertEqual(text, http_common.USER_AGENT)
        # 调用方注入额外头 / 覆盖 UA
        text, _ = http_common.fetch_text(
            url,
            retries=0,
            headers=http_common.headers_with_ua({"User-Agent": "CustomUA/9.9"}),
        )
        self.assertEqual(text, "CustomUA/9.9")
        merged = http_common.headers_with_ua({"Accept": "application/json"})
        self.assertEqual(merged["Accept"], "application/json")
        self.assertEqual(merged["User-Agent"], http_common.USER_AGENT)

    def test_429_retry_after_is_respected(self) -> None:
        httpd = self._server([
            ("respond", 429, {"Retry-After": "2"}, ""),
            ("respond", 200, {}, "ok"),
        ])
        with mock.patch.object(http_common.time, "sleep") as m_sleep, \
                mock.patch.object(http_common.random, "uniform", return_value=0.0):
            text, _ = http_common.fetch_text(
                self._url(httpd), retries=3, base_delay=1.0
            )
        self.assertEqual(text, "ok")
        self.assertEqual(httpd.request_count, 2)  # type: ignore[attr-defined]
        # 退避值 1.0 < Retry-After 2 → 必须等 2 秒
        m_sleep.assert_called_once_with(2.0)

    def test_exponential_backoff_500_then_200(self) -> None:
        httpd = self._server([
            ("respond", 500, {}, "boom"),
            ("respond", 500, {}, "boom"),
            ("respond", 500, {}, "boom"),
            ("respond", 200, {}, "ok"),
        ])
        with mock.patch.object(http_common.time, "sleep") as m_sleep, \
                mock.patch.object(http_common.random, "uniform", return_value=0.0):
            text, _ = http_common.fetch_text(
                self._url(httpd), retries=3, base_delay=1.0
            )
        self.assertEqual(text, "ok")
        self.assertEqual(httpd.request_count, 4)  # type: ignore[attr-defined]
        # 真指数退避 1*2^0, 1*2^1, 1*2^2（线性退避会是 1,2,3，可据此区分）
        self.assertEqual(
            [c.args[0] for c in m_sleep.call_args_list], [1.0, 2.0, 4.0]
        )

    def test_retry_exhausted_raises_http_error(self) -> None:
        httpd = self._server([
            ("respond", 503, {}, ""),
            ("respond", 503, {}, ""),
        ])
        with mock.patch.object(http_common.time, "sleep"), \
                mock.patch.object(http_common.random, "uniform", return_value=0.0):
            with self.assertRaises(http_common.HttpError) as cm:
                http_common.fetch_text(self._url(httpd), retries=1, base_delay=0.01)
        self.assertEqual(cm.exception.status, 503)
        self.assertEqual(httpd.request_count, 2)  # type: ignore[attr-defined]

    def test_404_and_403_not_retried(self) -> None:
        for status in (404, 403):
            with self.subTest(status=status):
                httpd = self._server([("respond", status, {}, "")])
                with self.assertRaises(http_common.HttpError) as cm:
                    http_common.fetch_text(self._url(httpd), retries=3)
                self.assertEqual(cm.exception.status, status)
                self.assertEqual(httpd.request_count, 1)  # type: ignore[attr-defined]

    def test_timeout_raises_after_retries(self) -> None:
        httpd = self._server([("sleep", 1.5), ("sleep", 1.5)])
        with mock.patch.object(http_common.time, "sleep"), \
                mock.patch.object(http_common.random, "uniform", return_value=0.0):
            with self.assertRaises(OSError) as cm:
                http_common.fetch_text(
                    self._url(httpd), timeout=0.3, retries=1, base_delay=0.01
                )
        self.assertNotIsInstance(cm.exception, http_common.HttpError)
        self.assertEqual(httpd.request_count, 2)  # type: ignore[attr-defined]

    def test_jitter_is_added(self) -> None:
        httpd = self._server([
            ("respond", 500, {}, ""),
            ("respond", 200, {}, "ok"),
        ])
        with mock.patch.object(http_common.time, "sleep") as m_sleep, \
                mock.patch.object(http_common.random, "uniform", return_value=0.7):
            http_common.fetch_text(self._url(httpd), retries=1, base_delay=1.0)
        # min(1*2^0, 30) + uniform(0,1)=0.7 → 1.7
        m_sleep.assert_called_once_with(1.7)

    def test_host_concurrency_limit(self) -> None:
        n_threads = 6
        httpd = self._server([("sleep", 0.15)] * n_threads)
        limiter = http_common.RateLimiter(
            max_per_second=1000.0, per_host_concurrency=2
        )
        host = f"{httpd.server_address[0]}:{httpd.server_address[1]}"
        errors: list[BaseException] = []

        def _work() -> None:
            try:
                with limiter.throttle(host):
                    http_common.fetch_text(
                        self._url(httpd), timeout=5, retries=0
                    )
            except BaseException as exc:  # noqa: BLE001 (收集到主线程断言)
                errors.append(exc)

        threads = [threading.Thread(target=_work) for _ in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(httpd.request_count, n_threads)  # type: ignore[attr-defined]
        self.assertEqual(httpd.max_active, 2)  # type: ignore[attr-defined]


class RateLimiterPrecisionTest(unittest.TestCase):
    """RateLimiter 限速精度：容许 ±30% 误差。"""

    def test_rate_precision_within_30pct(self) -> None:
        rate = 25.0
        n = 10
        limiter = http_common.RateLimiter(
            max_per_second=rate, per_host_concurrency=50
        )
        t0 = time.monotonic()
        for _ in range(n):
            with limiter.throttle("example.test"):
                pass
        elapsed = time.monotonic() - t0
        expected = (n - 1) / rate  # 第 1 次请求无需排队
        self.assertGreaterEqual(elapsed, expected * 0.7)
        self.assertLessEqual(elapsed, expected * 1.3 + 0.02)

    def test_idle_does_not_accumulate_debt(self) -> None:
        """空闲后突发不应受历史欠账影响（每请求 ≤1/rate 间隔）。"""
        rate = 50.0
        limiter = http_common.RateLimiter(
            max_per_second=rate, per_host_concurrency=50
        )
        with limiter.throttle("h"):  # 预热后空闲
            pass
        time.sleep(0.3)
        t0 = time.monotonic()
        for _ in range(5):
            with limiter.throttle("h"):
                pass
        elapsed = time.monotonic() - t0
        expected = 4 / rate
        self.assertLessEqual(elapsed, expected * 1.3 + 0.02)

    def test_invalid_params_rejected(self) -> None:
        with self.assertRaises(ValueError):
            http_common.RateLimiter(max_per_second=0)
        with self.assertRaises(ValueError):
            http_common.fetch_text("http://x/", backoff="nope")


class RetryAfterParseTest(unittest.TestCase):
    def test_seconds_format(self) -> None:
        self.assertEqual(http_common._parse_retry_after("3"), 3.0)
        self.assertEqual(http_common._parse_retry_after("0"), 0.0)

    def test_http_date_format(self) -> None:
        future = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=3))
        val = http_common._parse_retry_after(
            future.strftime("%a, %d %b %Y %H:%M:%S GMT")
        )
        self.assertIsNotNone(val)
        self.assertGreater(val, 1.5)
        self.assertLess(val, 4.5)

    def test_garbage_returns_none(self) -> None:
        self.assertIsNone(http_common._parse_retry_after(None))
        self.assertIsNone(http_common._parse_retry_after(""))
        self.assertIsNone(http_common._parse_retry_after("not-a-date"))


if __name__ == "__main__":
    unittest.main()
