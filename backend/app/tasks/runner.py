"""Single-instance background task runner with live log streaming, SQLite persistence & Excel export."""

from __future__ import annotations

import json
import logging
import threading
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select

from backend.app.browser.exceptions import (
    BrowserAlreadyRunningError,
    BrowserBinaryNotFoundError,
    BrowserClosedError,
    BrowserProfileInUseError,
)
from backend.app.browser.manager import BrowserManager
from backend.app.core.logging import get_logger
from backend.app.core.paths import AppPaths
from backend.app.browser.domains import platform_scope
from backend.app.browser.manager import BrowserConfig
from backend.app.core.timezone import format_cst_display, format_cst_iso, now_cst
from backend.app.db.database import DatabaseManager, ExecutionRecord, PlatformAccount
from backend.app.plugins.base import BasePlugin, PluginContext
from backend.app.spider.anti_risk import AntiRiskConfig
from backend.app.spider.context import TaskStoppedError, spider_runtime
from backend.app.tasks.exporter import export_rows_to_excel

logger = get_logger("tasks.runner")


class TaskBusyError(RuntimeError):
    """Raised when attempting to start a scraping task while another task is running."""


@dataclass
class TaskLogEntry:
    seq: int
    time: str
    level: str
    message: str


class _TaskLogBridgeHandler(logging.Handler):
    """Forwards spider/browser framework logs into the active task's live UI log stream."""

    def __init__(self, emit_fn) -> None:
        super().__init__(level=logging.INFO)
        self._emit_fn = emit_fn

    def emit(self, record: logging.LogRecord) -> None:
        try:
            lvl = record.levelname.upper()
            if lvl == "WARNING":
                lvl = "WARN"
            elif lvl not in {"INFO", "WARN", "ERROR"}:
                lvl = "INFO"
            message = record.getMessage()
            if record.exc_info:
                message = f"{message}\n{''.join(traceback.format_exception(*record.exc_info)).rstrip()}"
            self._emit_fn(lvl, message)
        except Exception:
            pass


class TaskRunner:
    """Executes one scraping plugin task at a time and persists ExecutionRecord + logs + Excel."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        paths: AppPaths,
        browser_manager: BrowserManager,
        anti_risk: AntiRiskConfig | None = None,
        url_cooldown_range: tuple[float, float] = (5.0, 12.0),
    ) -> None:
        self.db = db
        self.paths = paths
        self.browser_manager = browser_manager
        self.anti_risk = anti_risk
        self.url_cooldown_range = url_cooldown_range

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._worker: threading.Thread | None = None

        self._record_id: int | None = None
        self._plugin_id: str | None = None
        self._plugin_name: str | None = None
        self._status: str = "idle"  # idle | running | success | failed | cancelled
        self._collected_rows: int = 0
        self._started_at: str | None = None
        self._finished_at: str | None = None
        self._export_file: str | None = None
        self._error_message: str | None = None
        self._logs: list[TaskLogEntry] = []
        self._next_seq: int = 1
        self._task_log_path: Path | None = None

    def _append_log(self, level: str, message: str) -> None:
        ts = format_cst_display()
        with self._lock:
            entry = TaskLogEntry(
                seq=self._next_seq,
                time=ts,
                level=level,
                message=message,
            )
            self._next_seq += 1
            self._logs.append(entry)
            if len(self._logs) > 2000:
                self._logs = self._logs[-2000:]
            log_path = self._task_log_path

        if log_path is not None:
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as fp:
                    fp.write(f"{ts} +0800 | {level:<7} | {message}\n")
            except OSError:
                pass

    def start_task(self, plugin: BasePlugin, urls: list[str]) -> dict[str, Any]:
        cleaned_urls = [u.strip() for u in urls if u and u.strip()]
        if not cleaned_urls:
            raise ValueError("请至少输入一条有效的目标网址")

        with self._lock:
            if self._status == "running":
                raise TaskBusyError("当前已有采集任务正在运行，请等待完成或先停止当前任务。")
            if self.browser_manager.is_alive():
                raise BrowserAlreadyRunningError(
                    "检测到浏览器正被占用（如登录管理窗口未关闭），请先关闭后再启动采集。"
                )

            started_dt = now_cst()
            started_iso = format_cst_iso(started_dt)
            stamp = started_dt.strftime("%Y%m%d_%H%M%S")

            target_summary = (
                cleaned_urls[0]
                if len(cleaned_urls) == 1
                else f"{cleaned_urls[0]} 等 {len(cleaned_urls)} 条链接"
            )

            with self.db.session_factory() as session:
                record = ExecutionRecord(
                    plugin_name=plugin.meta.name,
                    target_url=target_summary,
                    target_urls=json.dumps(cleaned_urls, ensure_ascii=False),
                    status="running",
                    collected_rows=0,
                    duration_seconds=0.0,
                    started_at=started_iso,
                    created_at=started_iso,
                )
                session.add(record)
                session.commit()
                session.refresh(record)
                record_id = record.id

            task_log_path = self.paths.logs_dir / "tasks" / f"task_{record_id}_{stamp}.log"
            log_rel = self.paths.relative_label(task_log_path)
            with self.db.session_factory() as session:
                entity = session.scalar(
                    select(ExecutionRecord).where(ExecutionRecord.id == record_id)
                )
                if entity is not None:
                    entity.log_file = log_rel
                    session.commit()

            self._stop_event.clear()
            self._record_id = record_id
            self._plugin_id = plugin.meta.id
            self._plugin_name = plugin.meta.name
            self._status = "running"
            self._collected_rows = 0
            self._started_at = started_iso
            self._finished_at = None
            self._export_file = None
            self._error_message = None
            self._logs = []
            self._next_seq = 1
            self._task_log_path = task_log_path

            self._append_log(
                "INFO",
                f"任务 #{record_id} 已创建 | 插件={plugin.meta.name} 链接数={len(cleaned_urls)}",
            )

            worker = threading.Thread(
                target=self._run_worker,
                args=(record_id, plugin, cleaned_urls, stamp),
                daemon=True,
                name=f"spider-task-{record_id}",
            )
            self._worker = worker
            worker.start()

            return {
                "record_id": record_id,
                "plugin_id": plugin.meta.id,
                "plugin_name": plugin.meta.name,
                "status": "running",
            }

    @property
    def is_running(self) -> bool:
        """True while a collection task is in progress."""
        with self._lock:
            return self._status == "running"

    def stop_task(self) -> dict[str, Any]:
        with self._lock:
            if self._status != "running":
                return {"stopped": False, "message": "当前没有正在运行的采集任务"}
            self._stop_event.set()
            self._append_log("WARN", "已收到用户停止指令，正在安全中止采集并保存已采集数据...")
            return {"stopped": True, "message": "已发送停止信号，任务即将中止"}

    def get_snapshot(self, after_seq: int = 0) -> dict[str, Any]:
        with self._lock:
            delta_logs = [
                {
                    "seq": item.seq,
                    "time": item.time,
                    "level": item.level,
                    "message": item.message,
                }
                for item in self._logs
                if item.seq > after_seq
            ]
            return {
                "record_id": self._record_id,
                "plugin_id": self._plugin_id,
                "plugin_name": self._plugin_name,
                "status": self._status,
                "collected_rows": self._collected_rows,
                "started_at": self._started_at,
                "finished_at": self._finished_at,
                "export_file": self._export_file,
                "error_message": self._error_message,
                "logs": delta_logs,
                "last_seq": self._logs[-1].seq if self._logs else after_seq,
            }

    def _platform_domains(self, platform_key: str) -> tuple[str, ...]:
        """Cookie domains of one platform (derived from its site / login URLs)."""
        with self.db.session_factory() as session:
            account = session.scalar(
                select(PlatformAccount).where(PlatformAccount.platform_key == platform_key)
            )
        if account is None:
            return ()
        return platform_scope(platform_key, [account.site_url, account.login_url])

    def _run_worker(
        self,
        record_id: int,
        plugin: BasePlugin,
        urls: list[str],
        stamp: str,
    ) -> None:
        t0 = time.monotonic()
        collected_rows: list[dict[str, Any]] = []
        final_status = "success"
        error_msg: str | None = None

        # Bridge the whole diagnostic surface into the task log: the task log is the
        # only thing a user can send back when something goes wrong, so it must also
        # contain browser lifecycle probes, page keep-alive events and launcher decisions.
        bridge = _TaskLogBridgeHandler(self._append_log)
        bridged_names = (
            "media_spider.spider",
            "media_spider.browser",
            "media_spider.lifecycle",
            "media_spider.launcher",
            "media_spider.tasks.runner",
        )
        bridged_loggers = [logging.getLogger(name) for name in bridged_names]
        for lg in bridged_loggers:
            lg.addHandler(bridge)

        # Durable checkpoint: every collected batch is appended to a JSONL file as soon
        # as the plugin reports it, so data survives ANY interruption (exception, stop
        # request, browser closed, even the process being killed).
        live_rows: list[dict[str, Any]] = []
        checkpoint_path = self.paths.data_dir / "recovery" / f"task_{record_id}_{stamp}.jsonl"

        def _on_progress(count: int) -> None:
            with self._lock:
                self._collected_rows = count

        def _on_rows(new_rows: list[dict[str, Any]]) -> None:
            with self._lock:
                live_rows.extend(new_rows)
            try:
                checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
                with checkpoint_path.open("a", encoding="utf-8") as fp:
                    for row in new_rows:
                        fp.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                    fp.flush()
            except Exception as exc:  # noqa: BLE001 - checkpointing must not abort collection
                logger.warning("写入采集断点文件失败（采集继续，但中断时可能丢数据）: %s", exc)

        ctx = PluginContext(
            urls=urls,
            log_callback=self._append_log,
            stop_check=self._stop_event.is_set,
            progress_callback=_on_progress,
            url_cooldown_range=self.url_cooldown_range,
            rows_callback=_on_rows,
        )

        self._append_log(
            "INFO",
            f"任务 #{record_id} 开始执行 | 插件={plugin.meta.name}({plugin.meta.id}) "
            f"链接数={len(urls)} 浏览器模式={getattr(self.browser_manager, 'profile_mode', 'unknown')}",
        )
        try:
            driver = self.browser_manager.start(
                BrowserConfig(
                    platform_key=plugin.meta.platform,
                    allowed_domains=self._platform_domains(plugin.meta.platform),
                )
            )
            try:
                with spider_runtime(
                    driver,
                    browser_manager=self.browser_manager,
                    anti_risk=self.anti_risk,
                    stop_check=self._stop_event.is_set,
                ):
                    collected_rows = plugin.run(ctx)
            finally:
                self.browser_manager.close()

            abort_reason = getattr(ctx, "abort_reason", None)
            if abort_reason:
                final_status = "cancelled"
                error_msg = abort_reason
                self._append_log(
                    "WARN",
                    f"采集提前结束（原因：{abort_reason}），已保留 {len(collected_rows)} 条已采集数据",
                )
            elif self._stop_event.is_set():
                final_status = "cancelled"
        except TaskStoppedError:
            final_status = "cancelled"
            self._append_log("WARN", "任务已响应停止指令安全退出")
        except BrowserClosedError as exc:
            final_status = "cancelled"
            error_msg = str(exc)
            self._append_log("WARN", f"浏览器已关闭，任务提前结束：{exc}")
            logger.exception("任务 #%d 因浏览器关闭而中止（轨迹）", record_id)
        except (
            BrowserBinaryNotFoundError,
            BrowserAlreadyRunningError,
            BrowserProfileInUseError,
        ) as exc:
            final_status = "failed"
            error_msg = str(exc)
            self._append_log("ERROR", str(exc))
        except Exception as exc:
            final_status = "failed"
            error_msg = str(exc)
            logger.exception("任务 #%d 执行失败", record_id)
            self._append_log("ERROR", f"采集任务执行失败：{exc}")
        finally:
            for lg in bridged_loggers:
                lg.removeHandler(bridge)

        duration = round(max(0.0, time.monotonic() - t0), 2)
        finished_iso = format_cst_iso()
        export_rel: str | None = None

        # Best available data: rows returned by the plugin, or everything persisted via
        # the checkpoint callback when plugin.run() raised before returning.
        rows_to_export = list(collected_rows) if collected_rows else list(live_rows)
        if len(live_rows) > len(rows_to_export):
            self._append_log(
                "WARN",
                f"插件只返回了 {len(rows_to_export)} 条，但断点已持久化 {len(live_rows)} 条，"
                "改用断点数据导出",
            )
            rows_to_export = list(live_rows)
        interrupted = final_status != "success" or bool(getattr(ctx, "abort_reason", None))

        export_ok = False
        if rows_to_export:
            try:
                export_name = f"{plugin.meta.id}_task{record_id}_{stamp}.xlsx"
                export_path = self.paths.exports_dir / export_name
                export_rows_to_excel(
                    rows_to_export,
                    columns=plugin.meta.export_columns,
                    output_path=export_path,
                    sheet_name=plugin.meta.name,
                )
                export_rel = self.paths.relative_label(export_path)
                export_ok = True
                tail = "（中断前已采集的数据已全部保存）" if interrupted else ""
                self._append_log(
                    "SUCCESS",
                    f"结果已自动导出 Excel：{export_rel}（共 {len(rows_to_export)} 行）{tail}",
                )
            except Exception as exc:
                self._append_log(
                    "ERROR",
                    f"导出 Excel 失败：{exc}（断点数据保留在 "
                    f"{self.paths.relative_label(checkpoint_path)}，下次启动会自动重试导出）",
                )

        if export_ok or not rows_to_export:
            try:
                checkpoint_path.unlink(missing_ok=True)
            except OSError:
                pass

        with self.db.session_factory() as session:
            entity = session.scalar(select(ExecutionRecord).where(ExecutionRecord.id == record_id))
            if entity is not None:
                entity.status = final_status
                entity.collected_rows = len(rows_to_export)
                entity.duration_seconds = duration
                entity.export_file = export_rel
                entity.error_message = error_msg
                entity.finished_at = finished_iso
                session.commit()

        with self._lock:
            self._status = final_status
            self._collected_rows = len(rows_to_export)
            self._finished_at = finished_iso
            self._export_file = export_rel
            self._error_message = error_msg

        self._append_log(
            "SUCCESS" if final_status == "success" else "WARN",
            f"任务 #{record_id} 已结束 | 状态={final_status} 共采集={len(rows_to_export)} 条 耗时={duration:.1f}s",
        )

def recover_pending_checkpoints(paths: AppPaths, db: DatabaseManager) -> int:
    """Export data left in recovery checkpoints by a previous abrupt termination.

    Every running task appends collected rows to data/recovery/task_<id>_<stamp>.jsonl
    and removes the file once the Excel export succeeds. A file still present at
    startup therefore means the previous run was killed/crashed before exporting:
    export it now and attach the file to the matching execution record so the user
    can still download it.
    """
    recovery_dir = paths.data_dir / "recovery"
    if not recovery_dir.is_dir():
        return 0

    plugin_columns: dict[str, tuple[tuple[str, str], ...]] = {}
    try:
        from backend.app.plugins.registry import list_plugins

        for plugin in list_plugins():
            plugin_columns[plugin.meta.name] = tuple(plugin.meta.export_columns)
    except Exception:
        plugin_columns = {}

    recovered = 0
    for path in sorted(recovery_dir.glob("task_*.jsonl")):
        rows: list[dict[str, Any]] = []
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                rows.append(item)

        parts = path.stem.split("_")  # task_<id>_<stamp...>
        try:
            record_id = int(parts[1])
        except (IndexError, ValueError):
            record_id = 0
        stamp_part = "_".join(parts[2:]) or "recovery"

        if not rows:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            continue

        with db.session_factory() as session:
            entity = (
                session.scalar(select(ExecutionRecord).where(ExecutionRecord.id == record_id))
                if record_id
                else None
            )
            if entity is not None and entity.export_file:
                existing = paths.runtime_dir / entity.export_file
                if existing.is_file():
                    # Already exported in a previous run; only clean the stale checkpoint.
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    continue
            plugin_name = (entity.plugin_name if entity is not None else "") or "未知插件"
            columns = plugin_columns.get(plugin_name) or tuple((k, k) for k in rows[0].keys())
            export_path = paths.exports_dir / f"recovered_task{record_id}_{stamp_part}.xlsx"
            try:
                export_rows_to_excel(
                    rows,
                    columns=columns,
                    output_path=export_path,
                    sheet_name=plugin_name[:31],
                )
            except Exception as exc:  # noqa: BLE001 - keep the checkpoint for the next start
                logger.error("断点恢复导出失败 (%s): %s", path.name, exc)
                continue
            rel = paths.relative_label(export_path)
            if entity is not None and not entity.export_file:
                note = f"任务异常中断，已从断点恢复 {len(rows)} 条数据并导出：{rel}"
                entity.export_file = rel
                entity.collected_rows = max(int(entity.collected_rows or 0), len(rows))
                entity.error_message = (
                    f"{entity.error_message}；{note}" if entity.error_message else note
                )
                session.commit()
            logger.warning("已从断点文件 %s 恢复导出 %d 条数据 -> %s", path.name, len(rows), rel)
            recovered += 1
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
    return recovered
