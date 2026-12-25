"""Built-in anti-risk pacing: pre-action jitter, scroll intervals, and batch cooldowns."""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass

from backend.app.core.logging import get_logger

logger = get_logger("spider.anti_risk")


@dataclass(frozen=True)
class AntiRiskConfig:
    """Framework-enforced anti-risk timings and human-like scroll cadence."""

    # Random delay executed automatically before interactive actions.
    action_delay_range: tuple[float, float] = (0.3, 1.0)
    # Mandatory random interval enforced between consecutive scrolls (2-5s).
    scroll_interval_range: tuple[float, float] = (2.0, 5.0)
    # Random reading pause after each scroll completes.
    scroll_post_pause_range: tuple[float, float] = (0.5, 1.5)
    # Long cooldown every N scrolls (default: 20 scrolls -> 60-120s cooldown).
    scroll_batch_size: int = 20
    scroll_cooldown_range: tuple[float, float] = (60.0, 120.0)
    # Human-like JS segmented scroll defaults.
    scroll_distance_range: tuple[int, int] = (420, 760)
    scroll_segments_range: tuple[int, int] = (5, 9)
    scroll_segment_ms_range: tuple[int, int] = (55, 115)
    # Interruptible sleep slice interval for fast browser-close detection.
    liveness_poll_interval: float = 0.2

    # --- Restored legacy scroll cadence (original MediaSpider framework) ---
    # Delay between two segments of the original segmented scroll (1.0-2.5s).
    legacy_scroll_step_delay_range: tuple[float, float] = (1.0, 2.5)
    # Delay after the occasional backward "hesitation" step (0.5-1.2s).
    legacy_scroll_back_delay_range: tuple[float, float] = (0.5, 1.2)
    # Settle pause after a scroll finished (original SCROLL_SETTLE).
    legacy_scroll_settle_range: tuple[float, float] = (1.0, 2.5)
    # Probability of a backward hesitation step per segment (original 20%).
    legacy_scroll_pause_probability: float = 0.2
    # Backward hesitation distance range (original 20-50px).
    legacy_scroll_back_range: tuple[int, int] = (20, 50)
    # Segment size range for pixel scrolling (original 150-300px).
    legacy_scroll_segment_range: tuple[int, int] = (150, 300)
    # Maximum iterations when scrolling towards a page edge (original 30).
    legacy_scroll_edge_iterations: int = 30

    def validate(self) -> None:
        for name, pair in (
            ("action_delay_range", self.action_delay_range),
            ("scroll_interval_range", self.scroll_interval_range),
            ("scroll_post_pause_range", self.scroll_post_pause_range),
            ("scroll_cooldown_range", self.scroll_cooldown_range),
            ("legacy_scroll_step_delay_range", self.legacy_scroll_step_delay_range),
            ("legacy_scroll_back_delay_range", self.legacy_scroll_back_delay_range),
            ("legacy_scroll_settle_range", self.legacy_scroll_settle_range),
        ):
            low, high = pair
            if low < 0 or high < low:
                raise ValueError(f"非法防风控区间 {name}={pair}")
        if self.scroll_batch_size < 1:
            raise ValueError("scroll_batch_size 必须 >= 1")
        if self.liveness_poll_interval <= 0:
            raise ValueError("liveness_poll_interval 必须 > 0")
        if not 0.0 <= self.legacy_scroll_pause_probability <= 1.0:
            raise ValueError("legacy_scroll_pause_probability 必须在 0~1 之间")
        if self.legacy_scroll_edge_iterations < 1:
            raise ValueError("legacy_scroll_edge_iterations 必须 >= 1")
        for name, pair in (
            ("legacy_scroll_back_range", self.legacy_scroll_back_range),
            ("legacy_scroll_segment_range", self.legacy_scroll_segment_range),
        ):
            low, high = pair
            if low < 0 or high < low:
                raise ValueError(f"非法原版滚动区间 {name}={pair}")


class AntiRiskController:
    """Tracks scroll cadence and enforces uniform pre-action, scroll, and cooldown pacing."""

    def __init__(self, config: AntiRiskConfig | None = None) -> None:
        self.config = config or AntiRiskConfig()
        self.config.validate()
        self.scroll_count: int = 0
        self.cooldown_count: int = 0
        self._last_scroll_at: float | None = None

    def interruptible_sleep(
        self,
        seconds: float,
        alive_check: Callable[[], None],
    ) -> None:
        """Sleep in short slices, verifying browser liveness on every tick."""
        if seconds <= 0:
            alive_check()
            return
        deadline = time.monotonic() + seconds
        slice_sec = self.config.liveness_poll_interval
        while True:
            alive_check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(slice_sec, remaining))

    def before_action(self, alive_check: Callable[[], None]) -> float:
        """Enforce browser liveness and uniform random pre-action delay."""
        alive_check()
        low, high = self.config.action_delay_range
        delay = random.uniform(low, high) if high > 0 else 0.0
        if delay > 0:
            self.interruptible_sleep(delay, alive_check)
        return delay

    def before_scroll(self, alive_check: Callable[[], None]) -> dict[str, float]:
        """Enforce mandatory inter-scroll 2-5s interval and batch long cooldown."""
        alive_check()
        waited_cooldown = 0.0
        waited_interval = 0.0

        # 1. Batch long cooldown after every N scrolls (e.g. 20 scrolls -> 60-120s).
        if self.scroll_count > 0 and self.scroll_count % self.config.scroll_batch_size == 0:
            cool_low, cool_high = self.config.scroll_cooldown_range
            waited_cooldown = random.uniform(cool_low, cool_high)
            self.cooldown_count += 1
            logger.info(
                "触发分批防风控长冷却 | 已累计滚动 %d 次，本次冷却 %.1f 秒（第 %d 次冷却）",
                self.scroll_count,
                waited_cooldown,
                self.cooldown_count,
            )
            self.interruptible_sleep(waited_cooldown, alive_check)

        # 2. Mandatory randomized interval between two consecutive scrolls (default 2-5s).
        if self._last_scroll_at is not None:
            min_gap, max_gap = self.config.scroll_interval_range
            required_gap = random.uniform(min_gap, max_gap)
            elapsed = time.monotonic() - self._last_scroll_at
            remaining = required_gap - elapsed
            if remaining > 0:
                waited_interval = remaining
                self.interruptible_sleep(remaining, alive_check)

        return {
            "cooldown_seconds": round(waited_cooldown, 3),
            "interval_seconds": round(waited_interval, 3),
        }

    def after_scroll(self, alive_check: Callable[[], None]) -> float:
        """Record completed scroll and perform randomized post-scroll reading pause."""
        self.scroll_count += 1
        self._last_scroll_at = time.monotonic()

        low, high = self.config.scroll_post_pause_range
        pause = random.uniform(low, high) if high > 0 else 0.0
        if pause > 0:
            self.interruptible_sleep(pause, alive_check)
        return round(pause, 3)

    def choose_scroll_params(self, distance: int | None) -> tuple[int, int, int, int]:
        """Pick randomized human scroll distance and segment timing parameters."""
        actual_distance = (
            abs(int(distance))
            if distance is not None
            else random.randint(*self.config.scroll_distance_range)
        )
        segments = random.randint(*self.config.scroll_segments_range)
        min_ms, max_ms = self.config.scroll_segment_ms_range
        return actual_distance, segments, min_ms, max_ms
