"""重试策略（有限、可预测、带抖动、受预算约束）。

设计要点
--------
* **只重试瞬时错误**：``timeout`` / ``network_error`` / ``rate_limited`` / 5xx。
  永久失败（4xx 除 429、``policy_blocked``、``parse_error``、``not_a_feed``、``tls_error``）
  一律不重试——重试它们只会浪费时间预算并增加对方压力。
* **指数退避 + 抖动**：``delay = base * 2^(n-1)``，再叠加 ``±jitter`` 比例的随机抖动，
  上限 ``max_delay``。抖动使用可注入的 ``random.Random``，因此测试可完全确定。
* **尊重 ``Retry-After``**：服务端给出时优先采用（上限仍受项目配置约束）。
* **受整体时间预算约束**：调用方必须在每次 sleep 前检查剩余预算，
  本模块只负责计算"该等多久"。
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Optional

from ..domain.models import FetchStatus

#: 明确可重试的 HTTP 状态码（5xx + 429）
RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})


@dataclass(frozen=True)
class RetryPolicy:
    """重试配置。

    Attributes:
        max_attempts: 总尝试次数（含首次），必须 ≥1。
        base_delay_seconds: 第一次重试前的基准等待。
        max_delay_seconds: 单次等待上限。
        jitter_ratio: 抖动比例（0.3 表示 ±30%）。
    """

    max_attempts: int = 3
    base_delay_seconds: float = 0.5
    max_delay_seconds: float = 30.0
    jitter_ratio: float = 0.3

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts 必须 ≥ 1")
        if self.base_delay_seconds < 0 or self.max_delay_seconds < 0:
            raise ValueError("延迟不能为负")
        if not 0.0 <= self.jitter_ratio <= 1.0:
            raise ValueError("jitter_ratio 必须在 [0, 1]")

    @property
    def retries_allowed(self) -> int:
        """允许的重试次数（不含首次）。"""
        return self.max_attempts - 1

    def should_retry(self, status: FetchStatus, http_status: Optional[int]) -> bool:
        """判断一次失败是否值得重试。"""
        if status is FetchStatus.RATE_LIMITED:
            return True
        if status in (FetchStatus.TIMEOUT, FetchStatus.NETWORK_ERROR):
            return True
        # 5xx 与 429 之外的 HTTP 错误、以及 policy_blocked / parse_error /
        # not_a_feed / malformed / tls_error / cancelled 都是永久失败，不重试。
        return status is FetchStatus.HTTP_ERROR and http_status in RETRYABLE_HTTP_CODES

    def delay_for(
        self,
        attempt: int,
        retry_after_seconds: Optional[float] = None,
        rng: Optional[random.Random] = None,
    ) -> float:
        """计算第 ``attempt`` 次失败后应等待的秒数。

        Args:
            attempt: 已失败的次数（从 1 开始）。
            retry_after_seconds: 服务端 ``Retry-After``；给出时优先采用。
            rng: 可注入的随机源（测试用固定 seed 保证确定性）。

        Returns:
            等待秒数，位于 ``[0, max_delay_seconds]``。
        """
        if retry_after_seconds is not None and retry_after_seconds >= 0:
            return min(float(retry_after_seconds), self.max_delay_seconds)

        exponent = max(1, attempt) - 1
        raw = min(self.base_delay_seconds * (2**exponent), self.max_delay_seconds)
        source = rng or random.Random()
        spread = raw * self.jitter_ratio
        if spread <= 0:
            return float(raw)
        jittered: float = raw + source.uniform(-spread, spread)
        return max(0.0, min(jittered, self.max_delay_seconds))
