#!/usr/bin/env python3
"""
http_common.py — us-stock-research 各 fetch 脚本的共享 HTTP 层（纯标准库）。

背景（审计发现）：
scripts/ 下各 fetch 脚本重复实现 HTTP 逻辑，且多数无重试、无限速、单次请求
即成败——fetch_backpack_stock.py 以 10 并发打单主机 25 个端点；
fetch_news_sentiment.py 的 Google News 4 路并发无 429 退避。本模块把
「重试 + 退避 + 限速 + per-host 并发槽 + UA 头」收敛为一份实现供各脚本委托。

组件：
- fetch_text(): urllib 实现的 GET，真指数退避重试，尊重 Retry-After 头。
- HttpError: 携带 (status, url, reason) 的异常；403/404 等不重试直接抛出。
- HostSemaphore: per-host 并发信号量（threading 实现，进程内有效）。
- RateLimiter: 全局限速（默认 ≤5.5 req/s，与 SEC 合规要求一致）+
  per-host 并发槽（默认每 host 2），上下文管理器用法。
- USER_AGENT / headers_with_ua(): 统一 UA 与请求头构造，支持调用方注入额外头。

退避算法（真指数退避；README 旧描述"线性 1.2s/2.4s"是错误宣称）：
  第 n 次重试（n 从 0 计）等待时间 =
      min(base_delay * 2**n, max_delay) + random.uniform(0, base_delay)   # 抖动
  backoff='linear' 时为 base_delay * (n+1) + 抖动（兼容旧行为调试用）。
若响应带 Retry-After 头且 respect_retry_after=True，等待取
max(退避值, Retry-After 值)，Retry-After 支持秒数或 HTTP-date 两种格式，
最终等待整体封顶 max_delay（含抖动上限为 max_delay + base_delay）。

重试策略：对 429/500/502/503/504 重试；对 403/404 及其他非 2xx 状态码
不重试，直接抛 HttpError。网络层错误（超时、断连、重置等 OSError）同样
按退避重试，耗尽后抛原始异常。retries=N 表示首次尝试之外最多再试 N 次。
"""

from __future__ import annotations

import datetime as dt
import email.utils
import random
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from typing import Any, Iterator

USER_AGENT = "USStockResearch/1.0 (read-only public research; zero third-party deps)"

DEFAULT_TIMEOUT = 20
RETRYABLE_STATUSES = (429, 500, 502, 503, 504)


class HttpError(Exception):
    """HTTP 非 2xx 且不值得重试（或重试已耗尽）时抛出。

    属性:
        status: HTTP 状态码（int）
        url:    请求 URL
        reason: 状态原因短语（如 "Not Found"），可能为空
    """

    def __init__(self, status: int, url: str, reason: str = "") -> None:
        self.status = int(status)
        self.url = url
        self.reason = reason or ""
        msg = f"HTTP {self.status}"
        if self.reason:
            msg += f" {self.reason}"
        super().__init__(msg)


def headers_with_ua(
    extra_headers: dict[str, str] | None = None,
    user_agent: str = USER_AGENT,
) -> dict[str, str]:
    """构造带统一 UA 的请求头；extra_headers 可注入/覆盖任意头（含 User-Agent）。"""
    headers: dict[str, str] = {
        "User-Agent": user_agent,
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
    }
    if extra_headers:
        headers.update(extra_headers)
    return headers


def _parse_retry_after(value: str | None) -> float | None:
    """解析 Retry-After 头（秒数或 HTTP-date），返回秒数；无法解析返回 None。"""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return max(0.0, (parsed - dt.datetime.now(dt.timezone.utc)).total_seconds())


def _compute_delay(
    attempt: int,
    backoff: str,
    base_delay: float,
    max_delay: float,
    response_headers: Any,
    respect_retry_after: bool,
) -> float:
    """计算第 attempt 次重试前的等待秒数（含抖动与 Retry-After）。"""
    if backoff == "linear":
        delay = base_delay * (attempt + 1)
    else:  # 'exponential' —— 真指数退避：base_delay * 2**n
        delay = base_delay * (2 ** attempt)
    delay = min(delay, max_delay)
    # 抖动：random.uniform(0, base_delay)，避免并发客户端在同一时刻重试
    delay += random.uniform(0.0, base_delay)
    if respect_retry_after and response_headers is not None:
        try:
            raw_ra = response_headers.get("Retry-After")
        except AttributeError:
            raw_ra = None
        ra_seconds = _parse_retry_after(raw_ra)
        if ra_seconds is not None:
            delay = max(delay, ra_seconds)
    return min(delay, max_delay)


def fetch_text(
    url: str,
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = 3,
    backoff: str = "exponential",
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    respect_retry_after: bool = True,
    headers: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    """GET url 并返回 (text, final_headers)。

    参数:
        timeout:            单次请求超时（秒）
        retries:            首次尝试之外的最大重试次数
        backoff:            'exponential'（默认，base_delay*2^n+抖动）或 'linear'
        base_delay:         退避基数（秒），同时也是抖动幅度
        max_delay:          单次等待封顶（秒）
        respect_retry_after: 429/5xx 响应带 Retry-After 头时按其值等待（取退避与
                            Retry-After 的较大者，整体封顶 max_delay）
        headers:            请求头；None 时使用 headers_with_ua() 默认值

    返回:
        (response_text, response_headers) —— 2xx 时返回

    抛出:
        HttpError: 非 2xx 状态码。429/500/502/503/504 会重试，耗尽后抛出；
                   403/404 等其他状态码不重试，直接抛出。
        OSError 及其子类（URLError/TimeoutError 等）: 网络层错误，重试耗尽后
                   抛原始异常。
    """
    if backoff not in ("exponential", "linear"):
        raise ValueError(f"unknown backoff strategy: {backoff!r}")
    if retries < 0:
        raise ValueError("retries must be >= 0")
    req_headers = headers if headers is not None else headers_with_ua()

    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", errors="replace")
                return text, dict(resp.headers.items())
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            if status in RETRYABLE_STATUSES and attempt < retries:
                time.sleep(
                    _compute_delay(
                        attempt, backoff, base_delay, max_delay,
                        exc.headers, respect_retry_after,
                    )
                )
                continue
            reason = str(getattr(exc, "reason", "") or "")
            raise HttpError(status, url, reason) from exc
        except OSError:
            # 网络层错误（超时、断连、重置等）——HTTPError 已在上面的分支处理
            if attempt < retries:
                time.sleep(
                    _compute_delay(
                        attempt, backoff, base_delay, max_delay,
                        None, respect_retry_after,
                    )
                )
                continue
            raise
    raise RuntimeError("unreachable: fetch_text retry loop exited unexpectedly")


class HostSemaphore:
    """per-host 并发信号量（threading 实现，进程内有效，纯标准库）。

    同一 host 最多允许 per_host 个持有者并发进入 slot()；不同 host 互不干扰。
    """

    def __init__(self, per_host: int = 2) -> None:
        self._per_host = max(1, int(per_host))
        self._guard = threading.Lock()
        self._sems: dict[str, threading.Semaphore] = {}

    def _get(self, host: str) -> threading.Semaphore:
        with self._guard:
            sem = self._sems.get(host)
            if sem is None:
                sem = threading.Semaphore(self._per_host)
                self._sems[host] = sem
            return sem

    @contextmanager
    def slot(self, host: str) -> Iterator[None]:
        """申请 host 的并发槽，退出时释放。"""
        sem = self._get(host)
        sem.acquire()
        try:
            yield
        finally:
            sem.release()


class RateLimiter:
    """全局限速 + per-host 并发槽，线程安全，上下文管理器用法。

    默认 ≤5.5 req/s（与 SEC 合规要求一致），每 host 最多 2 并发。

    用法:
        limiter = RateLimiter()  # 或 http_common.DEFAULT_LIMITER
        with limiter.throttle("api.backpack.exchange"):
            text, headers = fetch_text(url)
    """

    def __init__(
        self,
        max_per_second: float = 5.5,
        per_host_concurrency: int = 2,
    ) -> None:
        if max_per_second <= 0:
            raise ValueError("max_per_second must be > 0")
        self._interval = 1.0 / float(max_per_second)
        self._lock = threading.Lock()
        self._next_slot = 0.0
        self._semaphore = HostSemaphore(per_host_concurrency)

    def _throttle_global(self) -> None:
        """保证相邻两次请求开始间隔 ≥ 1/max_per_second 秒。"""
        with self._lock:
            now = time.monotonic()
            if self._next_slot > now:
                time.sleep(self._next_slot - now)
            # max(now, ...)：空闲后从当前时刻重新起算，避免欠账式突发
            self._next_slot = max(now, self._next_slot) + self._interval

    @contextmanager
    def throttle(self, host: str) -> Iterator[None]:
        """先排队等全局速率空位，再占用 host 并发槽；退出时释放槽。"""
        self._throttle_global()
        with self._semaphore.slot(host):
            yield


DEFAULT_LIMITER = RateLimiter()
