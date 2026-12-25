"""Dashboard business and efficiency statistics sourced from execution_records."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import case, desc, func, select

from backend.app.core.timezone import format_cst_display, format_cst_iso, now_cst
from backend.app.db.database import ExecutionRecord

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

# Benchmark for estimating human effort saved: ~15 seconds to manually inspect & copy 1 comment row.
MANUAL_SECONDS_PER_ROW = 15.0


class PluginStatItem(BaseModel):
    plugin_name: str
    executions: int
    success_executions: int
    collected_rows: int
    avg_duration_seconds: float


class RecentRecordItem(BaseModel):
    id: int
    plugin_name: str
    target_url: str
    status: str
    collected_rows: int
    duration_seconds: float
    started_at: str


class DashboardStatsResponse(BaseModel):
    total_executions: int
    success_executions: int
    failed_executions: int
    success_rate: float
    total_collected_rows: int
    avg_duration_seconds: float
    total_duration_seconds: float
    today_executions: int
    today_collected_rows: int
    estimated_saved_minutes: float
    manual_seconds_per_row: float
    plugin_breakdown: list[PluginStatItem]
    recent_records: list[RecentRecordItem]
    server_time: str
    server_time_display: str


@router.get("/stats", response_model=DashboardStatsResponse, summary="采集业务统计与效率指标")
def get_dashboard_stats(request: Request) -> DashboardStatsResponse:
    """Aggregate business and efficiency KPIs from the execution_records table."""
    db = request.app.state.db
    current = now_cst()
    today_prefix = current.strftime("%Y-%m-%d")

    with db.session_factory() as session:
        summary_stmt = select(
            func.count(ExecutionRecord.id).label("total_executions"),
            func.coalesce(
                func.sum(case((ExecutionRecord.status == "success", 1), else_=0)),
                0,
            ).label("success_executions"),
            func.coalesce(
                func.sum(case((ExecutionRecord.status == "failed", 1), else_=0)),
                0,
            ).label("failed_executions"),
            func.coalesce(func.sum(ExecutionRecord.collected_rows), 0).label("total_collected_rows"),
            func.coalesce(func.sum(ExecutionRecord.duration_seconds), 0.0).label(
                "total_duration_seconds"
            ),
            func.coalesce(
                func.avg(
                    case(
                        (ExecutionRecord.duration_seconds > 0, ExecutionRecord.duration_seconds),
                        else_=None,
                    )
                ),
                0.0,
            ).label("avg_duration_seconds"),
            func.coalesce(
                func.sum(
                    case((ExecutionRecord.started_at.like(f"{today_prefix}%"), 1), else_=0)
                ),
                0,
            ).label("today_executions"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            ExecutionRecord.started_at.like(f"{today_prefix}%"),
                            ExecutionRecord.collected_rows,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("today_collected_rows"),
        )
        summary = session.execute(summary_stmt).one()

        plugin_stmt = (
            select(
                ExecutionRecord.plugin_name,
                func.count(ExecutionRecord.id).label("executions"),
                func.coalesce(
                    func.sum(case((ExecutionRecord.status == "success", 1), else_=0)),
                    0,
                ).label("success_executions"),
                func.coalesce(func.sum(ExecutionRecord.collected_rows), 0).label("collected_rows"),
                func.coalesce(
                    func.avg(
                        case(
                            (ExecutionRecord.duration_seconds > 0, ExecutionRecord.duration_seconds),
                            else_=None,
                        )
                    ),
                    0.0,
                ).label("avg_duration_seconds"),
            )
            .group_by(ExecutionRecord.plugin_name)
            .order_by(desc("collected_rows"), desc("executions"))
            .limit(10)
        )
        plugin_rows = session.execute(plugin_stmt).all()

        recent_stmt = (
            select(ExecutionRecord)
            .order_by(desc(ExecutionRecord.started_at), desc(ExecutionRecord.id))
            .limit(5)
        )
        recent_entities = session.scalars(recent_stmt).all()

    total_executions = int(summary.total_executions or 0)
    success_executions = int(summary.success_executions or 0)
    failed_executions = int(summary.failed_executions or 0)
    total_collected_rows = int(summary.total_collected_rows or 0)
    total_duration_seconds = round(float(summary.total_duration_seconds or 0.0), 2)
    avg_duration_seconds = round(float(summary.avg_duration_seconds or 0.0), 2)
    today_executions = int(summary.today_executions or 0)
    today_collected_rows = int(summary.today_collected_rows or 0)

    success_rate = (
        round((success_executions / total_executions) * 100.0, 1)
        if total_executions > 0
        else 0.0
    )

    estimated_manual_seconds = total_collected_rows * MANUAL_SECONDS_PER_ROW
    saved_seconds = max(0.0, estimated_manual_seconds - total_duration_seconds)
    estimated_saved_minutes = round(saved_seconds / 60.0, 1)

    return DashboardStatsResponse(
        total_executions=total_executions,
        success_executions=success_executions,
        failed_executions=failed_executions,
        success_rate=success_rate,
        total_collected_rows=total_collected_rows,
        avg_duration_seconds=avg_duration_seconds,
        total_duration_seconds=total_duration_seconds,
        today_executions=today_executions,
        today_collected_rows=today_collected_rows,
        estimated_saved_minutes=estimated_saved_minutes,
        manual_seconds_per_row=MANUAL_SECONDS_PER_ROW,
        plugin_breakdown=[
            PluginStatItem(
                plugin_name=row.plugin_name,
                executions=int(row.executions or 0),
                success_executions=int(row.success_executions or 0),
                collected_rows=int(row.collected_rows or 0),
                avg_duration_seconds=round(float(row.avg_duration_seconds or 0.0), 2),
            )
            for row in plugin_rows
        ],
        recent_records=[
            RecentRecordItem(
                id=item.id,
                plugin_name=item.plugin_name,
                target_url=item.target_url,
                status=item.status,
                collected_rows=item.collected_rows,
                duration_seconds=round(item.duration_seconds, 2),
                started_at=item.started_at,
            )
            for item in recent_entities
        ],
        server_time=format_cst_iso(current),
        server_time_display=format_cst_display(current),
    )
