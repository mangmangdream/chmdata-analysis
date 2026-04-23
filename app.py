#!/usr/bin/env python3
"""Interactive Streamlit app for Oracle CHM log exploration."""

from __future__ import annotations

import math
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

import chm_log_visualizer as chm


st.set_page_config(
    page_title="CHM Data Explorer",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)


SUMMARY_CATEGORY_ORDER = [
    "CPU与负载",
    "内存",
    "磁盘与分页",
    "网络",
    "进程与文件",
    "系统与中断",
    "容量与配置",
    "其他",
]


def collect_summary_metric_names(samples: list[chm.Sample]) -> list[str]:
    metrics = {
        key
        for sample in samples
        for key, value in sample.raw.get("SUMMARY", {}).items()
        if isinstance(value, (int, float)) and key != "PROCESS_AGGREGATE"
    }
    return sorted(metrics)


@st.cache_data(show_spinner=False)
def load_dataset(input_path: str) -> dict[str, object]:
    path = Path(input_path).expanduser().resolve()
    samples, files = chm.load_input_samples(path)
    metric_names = collect_summary_metric_names(samples)

    summary_rows = []
    cpu_rows = []
    proc_agg_rows = []
    proc_detail_rows = []

    for sample in samples:
        summary = sample.raw.get("SUMMARY", {})
        base_row = {
            "timestamp": sample.timestamp,
            "hostname": str(sample.raw.get("HOSTNAME", "")),
            "source": sample.source,
        }
        summary_row = dict(base_row)
        for metric in metric_names:
            value = summary.get(metric)
            summary_row[metric] = float(value) if isinstance(value, (int, float)) else None
        summary_rows.append(summary_row)

        for row in sample.raw.get("CPUS", {}).get("CPU_DATA", []):
            cpu_rows.append(
                {
                    **base_row,
                    "cpu_id": int(row[0]),
                    "system_pct": float(row[1]),
                    "user_pct": float(row[2]),
                    "nice_pct": float(row[3]),
                    "usage_pct": float(row[4]),
                    "iowait_pct": float(row[5]) if len(row) > 5 else None,
                }
            )

        process_aggregate = summary.get("PROCESS_AGGREGATE", {})
        for sid, categories in process_aggregate.items():
            if sid == "HEADER":
                continue
            for category, values in categories.items():
                proc_agg_rows.append(
                    {
                        **base_row,
                        "group": f"{sid}/{category}",
                        "cpu_pct": float(values[0]),
                        "private_mem_gb": float(values[1]) / chm.KB_PER_GB,
                        "max_shmem_mb": float(values[2]) / 1024.0,
                        "threads": float(values[3]),
                        "fds": float(values[4]),
                        "processes": float(values[5]),
                        "ior_mb": float(values[6]) / 1024.0,
                        "iow_mb": float(values[7]) / 1024.0,
                    }
                )

        for row in sample.raw.get("PROCESS", {}).get("PROC_DATA", []):
            proc_detail_rows.append(
                {
                    **base_row,
                    "process_name": str(row[0]),
                    "pid": int(row[1]),
                    "ppid": int(row[2]),
                    "tid": int(row[3]),
                    "cumulative_cpu_us": float(row[4]),
                    "cpu_pct": float(row[5]),
                    "system_cpu_pct": float(row[6]),
                    "user_cpu_pct": float(row[7]),
                    "private_mem_gb": float(row[8]) / chm.KB_PER_GB,
                    "shared_mem_mb": float(row[9]) / 1024.0,
                    "fds": float(row[10]),
                    "threads": float(row[11]),
                    "priority": float(row[12]),
                    "nice": float(row[13]),
                    "state": str(row[14]),
                    "sched_class": str(row[15]),
                }
            )

    summary_df = pd.DataFrame(summary_rows).sort_values("timestamp")
    cpu_df = pd.DataFrame(cpu_rows).sort_values(["timestamp", "cpu_id"])
    proc_df = pd.DataFrame(proc_agg_rows).sort_values(["timestamp", "group"])
    proc_detail_df = pd.DataFrame(proc_detail_rows).sort_values(["timestamp", "process_name", "pid"])

    return {
        "samples": samples,
        "files": files,
        "summary_df": summary_df,
        "cpu_df": cpu_df,
        "proc_df": proc_df,
        "proc_detail_df": proc_detail_df,
        "metric_names": metric_names,
    }


def normalize_interval_spec(interval_spec: str, samples: list[chm.Sample]) -> tuple[int, str]:
    parsed = chm.parse_interval_spec(interval_spec)
    seconds = parsed if parsed is not None else chm.infer_slot_seconds(samples)
    return seconds, chm.format_interval_label(seconds, parsed is None)


def resample_summary(
    summary_df: pd.DataFrame,
    metrics: list[str],
    interval_seconds: int,
    aggregation: str,
) -> pd.DataFrame:
    if summary_df.empty:
        return pd.DataFrame()

    if aggregation == "raw":
        return summary_df[["timestamp"] + metrics].sort_values("timestamp").reset_index(drop=True)

    work_df = summary_df[["timestamp"] + metrics].copy()
    work_df["slot"] = work_df["timestamp"].dt.floor(f"{interval_seconds}s")
    grouped = work_df.groupby("slot", as_index=False)

    if aggregation == "last":
        result = grouped[metrics].last()
    elif aggregation == "mean":
        result = grouped[metrics].mean()
    elif aggregation == "max":
        result = grouped[metrics].max()
    elif aggregation == "min":
        result = grouped[metrics].min()
    elif aggregation == "sum":
        result = grouped[metrics].sum()
    else:
        raise ValueError(f"Unsupported aggregation: {aggregation}")

    return result.rename(columns={"slot": "timestamp"}).sort_values("timestamp")


def resample_cpu_heatmap(cpu_df: pd.DataFrame, interval_seconds: int, aggregation: str) -> pd.DataFrame:
    if cpu_df.empty:
        return pd.DataFrame()
    if aggregation == "raw":
        return cpu_df[["timestamp", "cpu_id", "usage_pct"]].sort_values(["timestamp", "cpu_id"]).reset_index(drop=True)
    work_df = cpu_df.copy()
    work_df["slot"] = work_df["timestamp"].dt.floor(f"{interval_seconds}s")
    grouped = work_df.groupby(["slot", "cpu_id"], as_index=False)["usage_pct"]
    if aggregation == "last":
        result = grouped.last()
    elif aggregation == "mean":
        result = grouped.mean()
    elif aggregation == "max":
        result = grouped.max()
    elif aggregation == "min":
        result = grouped.min()
    elif aggregation == "sum":
        result = grouped.sum()
    else:
        raise ValueError(f"Unsupported aggregation: {aggregation}")
    return result.rename(columns={"slot": "timestamp"}).sort_values(["timestamp", "cpu_id"])


def resample_process_aggregate(proc_df: pd.DataFrame, interval_seconds: int, aggregation: str) -> pd.DataFrame:
    if proc_df.empty:
        return pd.DataFrame()
    metric_columns = ["cpu_pct", "private_mem_gb", "max_shmem_mb", "threads", "fds", "processes", "ior_mb", "iow_mb"]
    if aggregation == "raw":
        return proc_df[["timestamp", "group"] + metric_columns].sort_values(["timestamp", "group"]).reset_index(drop=True)
    work_df = proc_df.copy()
    work_df["slot"] = work_df["timestamp"].dt.floor(f"{interval_seconds}s")
    grouped = work_df.groupby(["slot", "group"], as_index=False)[metric_columns]
    if aggregation == "last":
        result = grouped.last()
    elif aggregation == "mean":
        result = grouped.mean()
    elif aggregation == "max":
        result = grouped.max()
    elif aggregation == "min":
        result = grouped.min()
    elif aggregation == "sum":
        result = grouped.sum()
    else:
        raise ValueError(f"Unsupported aggregation: {aggregation}")
    return result.rename(columns={"slot": "timestamp"}).sort_values(["timestamp", "group"])


def resample_process_detail(proc_df: pd.DataFrame, interval_seconds: int, aggregation: str) -> pd.DataFrame:
    if proc_df.empty:
        return pd.DataFrame()
    metric_columns = ["cpu_pct", "system_cpu_pct", "user_cpu_pct", "private_mem_gb", "shared_mem_mb", "fds", "threads"]
    id_columns = ["process_name", "pid", "ppid", "tid", "state", "sched_class"]
    if aggregation == "raw":
        return proc_df[["timestamp"] + id_columns + metric_columns].sort_values(["timestamp", "process_name", "pid"]).reset_index(drop=True)
    work_df = proc_df.copy()
    work_df["slot"] = work_df["timestamp"].dt.floor(f"{interval_seconds}s")
    grouped = work_df.groupby(["slot", "process_name", "pid"], as_index=False)
    if aggregation == "last":
        result = grouped[["ppid", "tid", "state", "sched_class"] + metric_columns].last()
    elif aggregation == "mean":
        result = grouped[metric_columns].mean()
    elif aggregation == "max":
        result = grouped[metric_columns].max()
    elif aggregation == "min":
        result = grouped[metric_columns].min()
    elif aggregation == "sum":
        result = grouped[metric_columns].sum()
    else:
        raise ValueError(f"Unsupported aggregation: {aggregation}")
    return result.rename(columns={"slot": "timestamp"}).sort_values(["timestamp", "process_name", "pid"])


def render_overview(summary_df: pd.DataFrame, interval_label: str, files: list[Path]) -> None:
    if summary_df.empty:
        st.warning("没有可展示的数据。")
        return

    metric1, metric2, metric3, metric4 = st.columns(4)
    with metric1:
        st.metric("样本数", f"{len(summary_df):,}")
    with metric2:
        st.metric("输入文件", str(len(files)))
    with metric3:
        st.metric("时间范围", f"{summary_df['timestamp'].min():%Y-%m-%d %H:%M:%S} -> {summary_df['timestamp'].max():%Y-%m-%d %H:%M:%S}")
    with metric4:
        st.metric("当前时间粒度", interval_label)


def render_metric_explorer(summary_df: pd.DataFrame, selected_metrics: list[str], interval_seconds: int, aggregation: str) -> None:
    if not selected_metrics:
        st.info("请选择至少一个指标。")
        return

    bucket_counts = (
        summary_df.assign(slot=summary_df["timestamp"].dt.floor(f"{interval_seconds}s"))
        .groupby("slot")
        .size()
    )
    if not bucket_counts.empty:
        st.caption(
            f"当前时间粒度下共有 {len(bucket_counts)} 个时间桶，平均每桶 {bucket_counts.mean():.2f} 个样本，最大 {int(bucket_counts.max())} 个样本。"
        )

    resampled_df = resample_summary(summary_df, selected_metrics, interval_seconds, aggregation)
    if resampled_df.empty:
        st.warning("当前筛选条件下没有指标数据。")
        return

    metric_count = len(selected_metrics)
    st.caption(f"当前展示 {metric_count} 个指标，每个指标单独一张图。")

    for idx in range(0, metric_count, 2):
        columns = st.columns(2)
        for col, metric in zip(columns, selected_metrics[idx : idx + 2]):
            with col:
                metric_df = resampled_df[["timestamp", metric]].dropna(subset=[metric])
                st.markdown(f"**{metric}**")
                st.caption(chm.metric_helper_text(metric))
                if metric_df.empty:
                    st.info("当前筛选条件下该指标没有数据。")
                    continue
                fig = px.line(
                    metric_df,
                    x="timestamp",
                    y=metric,
                    render_mode="svg",
                )
                fig.update_traces(mode="lines+markers", hovertemplate="时间=%{x}<br>值=%{y:.2f}<extra></extra>")
                fig.update_layout(
                    height=280,
                    hovermode="x unified",
                    showlegend=False,
                    margin=dict(l=20, r=20, t=20, b=20),
                    yaxis_title=metric,
                    xaxis_title="",
                )
                st.plotly_chart(fig, use_container_width=True)

    with st.expander("聚合数据表"):
        st.dataframe(resampled_df[["timestamp"] + selected_metrics], use_container_width=True, height=320)


def render_cpu_heatmap(cpu_df: pd.DataFrame, interval_seconds: int, aggregation: str) -> None:
    if cpu_df.empty:
        st.info("当前筛选条件下没有 CPU 数据。")
        return

    heat_df = resample_cpu_heatmap(cpu_df, interval_seconds, aggregation)
    if heat_df.empty:
        st.info("CPU 热力图暂无数据。")
        return

    pivot = heat_df.pivot(index="cpu_id", columns="timestamp", values="usage_pct").sort_index()
    fig = go.Figure(
        data=go.Heatmap(
            z=pivot.values,
            x=pivot.columns,
            y=pivot.index,
            colorscale="YlOrRd",
            hoverongaps=True,
            colorbar=dict(title="CPU %"),
            hovertemplate="时间=%{x}<br>CPU=%{y}<br>使用率=%{z:.2f}%<extra></extra>",
        )
    )
    fig.update_layout(height=720, margin=dict(l=20, r=20, t=20, b=20))
    st.plotly_chart(fig, use_container_width=True)


def render_process_aggregate(proc_df: pd.DataFrame, interval_seconds: int, aggregation: str) -> None:
    if proc_df.empty:
        st.info("当前筛选条件下没有 PROCESS_AGGREGATE 数据。")
        return

    metric_map = {
        "CPU %": "cpu_pct",
        "Private Mem (GB)": "private_mem_gb",
        "Processes": "processes",
        "Threads": "threads",
        "Read MB/s": "ior_mb",
        "Write MB/s": "iow_mb",
        "FDs": "fds",
    }

    metric_label = st.selectbox("聚合指标", list(metric_map.keys()), key="proc_metric")
    metric_name = metric_map[metric_label]

    resampled = resample_process_aggregate(proc_df, interval_seconds, aggregation)
    if resampled.empty:
        st.info("PROCESS_AGGREGATE 重采样后无数据。")
        return

    top_groups = (
        resampled.groupby("group")[metric_name]
        .max()
        .sort_values(ascending=False)
        .head(8)
        .index.tolist()
    )
    groups_key = f"proc_groups_{metric_name}"
    chosen_groups = st.multiselect(
        "进程聚合组",
        options=sorted(resampled["group"].unique()),
        default=top_groups,
        key=groups_key,
    )
    filtered = resampled[resampled["group"].isin(chosen_groups)]
    if filtered.empty:
        st.info("请选择至少一个进程聚合组。")
        return

    fig = px.line(
        filtered,
        x="timestamp",
        y=metric_name,
        color="group",
        render_mode="svg",
    )
    fig.update_layout(
        height=520,
        hovermode="x unified",
        legend_title_text="Group",
        margin=dict(l=20, r=20, t=20, b=20),
    )
    st.plotly_chart(fig, use_container_width=True)
    with st.expander("聚合数据表"):
        st.dataframe(filtered[["timestamp", "group", metric_name]], use_container_width=True, height=320)


def render_process_detail(proc_detail_df: pd.DataFrame, interval_seconds: int, aggregation: str) -> None:
    if proc_detail_df.empty:
        st.info("当前筛选条件下没有进程明细数据。")
        return

    metric_map = {
        "CPU %": "cpu_pct",
        "System CPU %": "system_cpu_pct",
        "User CPU %": "user_cpu_pct",
        "Private Mem (GB)": "private_mem_gb",
        "Shared Mem (MB)": "shared_mem_mb",
        "FDs": "fds",
        "Threads": "threads",
    }
    metric_label = st.selectbox("进程排序指标", list(metric_map.keys()), key="proc_detail_metric")
    metric_name = metric_map[metric_label]
    top_n = st.slider("Top N 进程", min_value=5, max_value=50, value=15, step=5)
    process_search = st.text_input("进程名搜索", value="", key="proc_detail_search")
    group_mode = st.radio("进程视角", ["按进程名", "按 PID"], horizontal=True)

    resampled = resample_process_detail(proc_detail_df, interval_seconds, aggregation)
    if resampled.empty:
        st.info("进程明细重采样后没有数据。")
        return

    if process_search:
        resampled = resampled[resampled["process_name"].str.contains(process_search, case=False, na=False)]
    if resampled.empty:
        st.info("没有匹配的进程。")
        return

    group_column = "process_name" if group_mode == "按进程名" else "pid"
    score = (
        resampled.groupby(group_column)[metric_name]
        .max()
        .sort_values(ascending=False)
        .head(top_n)
    )
    top_items = score.index.tolist()
    filtered = resampled[resampled[group_column].isin(top_items)].copy()
    if filtered.empty:
        st.info("当前条件下没有可展示的 Top 进程。")
        return

    st.caption(f"基于 `{metric_label}` 取 Top {len(top_items)}。可先缩小时间范围或使用搜索提升可读性。")

    trend_fig = px.line(
        filtered,
        x="timestamp",
        y=metric_name,
        color=group_column,
        render_mode="svg",
    )
    trend_fig.update_layout(
        height=560,
        hovermode="x unified",
        legend_title_text=group_column,
        margin=dict(l=20, r=20, t=20, b=20),
    )
    st.plotly_chart(trend_fig, use_container_width=True)

    latest_ts = filtered["timestamp"].max()
    latest = (
        filtered[filtered["timestamp"] == latest_ts]
        .sort_values(metric_name, ascending=False)
        .head(top_n)
    )

    col1, col2 = st.columns([1.2, 1])
    with col1:
        st.markdown(f"**最新时间槽 Top {top_n}**")
        st.dataframe(
            latest[["timestamp", "process_name", "pid", metric_name, "private_mem_gb", "fds", "threads", "state"]],
            use_container_width=True,
            height=420,
        )
    with col2:
        ranking = score.reset_index()
        ranking.columns = [group_column, metric_name]
        bar_fig = px.bar(ranking, x=metric_name, y=group_column, orientation="h")
        bar_fig.update_layout(height=420, margin=dict(l=20, r=20, t=20, b=20), yaxis={"categoryorder": "total ascending"})
        st.plotly_chart(bar_fig, use_container_width=True)

    selected_process = st.selectbox(
        "查看单个进程趋势",
        options=top_items,
        key="proc_detail_focus",
    )
    focused = filtered[filtered[group_column] == selected_process].sort_values("timestamp")
    focus_fig = px.line(focused, x="timestamp", y=metric_name, render_mode="svg")
    focus_fig.update_traces(mode="lines+markers")
    focus_fig.update_layout(height=320, margin=dict(l=20, r=20, t=20, b=20), title=f"{selected_process} - {metric_label}")
    st.plotly_chart(focus_fig, use_container_width=True)


def main() -> None:
    st.title("Oracle CHM Data Explorer")
    st.caption("动态加载目录中的 CHM 日志，按时间粒度聚合并交互式浏览指标。")

    default_input = str((Path.cwd() / "input").resolve()) if (Path.cwd() / "input").exists() else str(Path.cwd().resolve())

    with st.sidebar:
        st.header("数据源")
        input_path = st.text_input("日志目录或文件", value=default_input)
        interval_spec = st.selectbox("时间粒度", ["auto", "5s", "15s", "30s", "1m", "5m", "15m"], index=0)
        aggregation = st.selectbox("聚合方式", ["raw", "last", "mean", "max", "min", "sum"], index=1)

    try:
        dataset = load_dataset(input_path)
    except Exception as exc:  # pragma: no cover - surfaced to UI
        st.error(str(exc))
        return

    samples = dataset["samples"]
    files = dataset["files"]
    summary_df = dataset["summary_df"].copy()
    cpu_df = dataset["cpu_df"].copy()
    proc_df = dataset["proc_df"].copy()
    proc_detail_df = dataset["proc_detail_df"].copy()
    metric_names = dataset["metric_names"]

    interval_seconds, interval_label = normalize_interval_spec(interval_spec, samples)

    with st.sidebar:
        st.header("筛选")
        hostnames = sorted(summary_df["hostname"].dropna().unique().tolist())
        selected_hosts = st.multiselect("主机", hostnames, default=hostnames)
        sources = sorted(summary_df["source"].dropna().unique().tolist())
        selected_sources = st.multiselect("来源文件", sources, default=sources)

        min_time = summary_df["timestamp"].min().to_pydatetime()
        max_time = summary_df["timestamp"].max().to_pydatetime()
        time_range = st.slider(
            "时间范围",
            min_value=min_time,
            max_value=max_time,
            value=(min_time, max_time),
            format="YYYY-MM-DD HH:mm:ss",
        )

        categories = [category for category in SUMMARY_CATEGORY_ORDER if any(chm.classify_summary_metric(metric) == category for metric in metric_names)]
        selected_categories = st.multiselect("指标分类", categories, default=categories)
        metric_search = st.text_input("指标搜索", value="")

    summary_df = summary_df[
        summary_df["hostname"].isin(selected_hosts)
        & summary_df["source"].isin(selected_sources)
        & summary_df["timestamp"].between(pd.Timestamp(time_range[0]), pd.Timestamp(time_range[1]))
    ]
    cpu_df = cpu_df[
        cpu_df["hostname"].isin(selected_hosts)
        & cpu_df["source"].isin(selected_sources)
        & cpu_df["timestamp"].between(pd.Timestamp(time_range[0]), pd.Timestamp(time_range[1]))
    ]
    proc_df = proc_df[
        proc_df["hostname"].isin(selected_hosts)
        & proc_df["source"].isin(selected_sources)
        & proc_df["timestamp"].between(pd.Timestamp(time_range[0]), pd.Timestamp(time_range[1]))
    ]
    proc_detail_df = proc_detail_df[
        proc_detail_df["hostname"].isin(selected_hosts)
        & proc_detail_df["source"].isin(selected_sources)
        & proc_detail_df["timestamp"].between(pd.Timestamp(time_range[0]), pd.Timestamp(time_range[1]))
    ]

    filtered_metric_names = [
        metric
        for metric in metric_names
        if chm.classify_summary_metric(metric) in selected_categories
        and metric_search.lower() in metric.lower()
    ]

    render_overview(summary_df, interval_label, files)

    tab_metrics, tab_cpu, tab_proc_detail, tab_table = st.tabs(
        ["指标趋势", "CPU 热力图", "进程明细分析", "原始数据"]
    )

    with tab_metrics:
        render_metric_explorer(summary_df, filtered_metric_names, interval_seconds, aggregation)

    with tab_cpu:
        render_cpu_heatmap(cpu_df, interval_seconds, aggregation)

    with tab_proc_detail:
        render_process_detail(proc_detail_df, interval_seconds, aggregation)

    with tab_table:
        visible_columns = ["timestamp", "hostname", "source"] + filtered_metric_names
        st.dataframe(summary_df[visible_columns], use_container_width=True, height=520)


if __name__ == "__main__":
    main()
