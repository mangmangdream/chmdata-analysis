#!/usr/bin/env python3
"""Generate an HTML visualization report from Oracle CHM JSONL logs."""

from __future__ import annotations

import argparse
import html
import json
import math
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any


KB_PER_GB = 1024 * 1024
SVG_NS = "http://www.w3.org/2000/svg"


@dataclass
class Sample:
    timestamp: datetime
    raw: dict[str, Any]
    source: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Visualize Oracle CHM JSONL logs as a standalone HTML report."
    )
    parser.add_argument("input_path", help="Path to a CHM log file or a directory containing log files")
    parser.add_argument(
        "-o",
        "--output",
        help="Output HTML path. Defaults to <logfile>.html",
    )
    parser.add_argument(
        "--interval",
        default="auto",
        help="Time slot interval for charts. Examples: auto, 5s, 15s, 1m, 5m, 60",
    )
    return parser.parse_args()


def parse_timestamp(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d %H.%M.%S%z")


def format_filename_timestamp(value: datetime) -> str:
    return value.strftime("%Y-%m-%d_%H-%M-%S")


def parse_interval_spec(value: str) -> int | None:
    text = value.strip().lower()
    if text == "auto":
        return None
    if text.isdigit():
        seconds = int(text)
    else:
        match = re.fullmatch(r"(\d+)([sm])", text)
        if not match:
            raise ValueError(f"Invalid interval: {value}. Use auto, 5s, 15s, 1m, 5m, or raw seconds.")
        amount = int(match.group(1))
        unit = match.group(2)
        seconds = amount if unit == "s" else amount * 60
    if seconds <= 0:
        raise ValueError("Interval must be greater than 0 seconds.")
    return seconds


def format_interval_label(seconds: int, is_auto: bool) -> str:
    if seconds % 60 == 0:
        base = f"{seconds // 60}m"
    else:
        base = f"{seconds}s"
    return f"{base} (auto)" if is_auto else base


def load_samples(path: Path) -> list[Sample]:
    samples: list[Sample] = []
    decoder = json.JSONDecoder()
    text = path.read_text(encoding="utf-8")
    idx = 0
    length = len(text)
    while idx < length:
        while idx < length and text[idx].isspace():
            idx += 1
        if idx >= length:
            break
        try:
            raw, next_idx = decoder.raw_decode(text, idx)
        except json.JSONDecodeError as exc:
            line_no = text.count("\n", 0, idx) + 1
            raise ValueError(f"Invalid JSON near line {line_no}: {exc}") from exc
        samples.append(Sample(timestamp=parse_timestamp(raw["TIMESTAMP"]), raw=raw, source=path.name))
        idx = next_idx
    if not samples:
        raise ValueError("No samples found in the input file.")
    return samples


def discover_log_files(input_path: Path) -> list[Path]:
    if input_path.is_file():
        return [input_path]
    if not input_path.is_dir():
        raise ValueError(f"Input path does not exist: {input_path}")
    files = sorted(
        file
        for file in input_path.rglob("*.log")
        if file.is_file() and file.suffix == ".log"
    )
    if not files:
        raise ValueError(f"No .log files found in directory: {input_path}")
    return files


def load_input_samples(input_path: Path) -> tuple[list[Sample], list[Path]]:
    files = discover_log_files(input_path)
    samples: list[Sample] = []
    for file in files:
        samples.extend(load_samples(file))
    samples.sort(key=lambda sample: sample.timestamp)

    deduped: list[Sample] = []
    seen: set[tuple[datetime, str]] = set()
    for sample in samples:
        hostname = str(sample.raw.get("HOSTNAME", ""))
        key = (sample.timestamp, hostname)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(sample)
    if not deduped:
        raise ValueError("No samples found after merging input files.")
    return deduped, files


def default_output_path(input_path: Path, samples: list[Sample]) -> Path:
    start = format_filename_timestamp(samples[0].timestamp)
    end = format_filename_timestamp(samples[-1].timestamp)
    filename = f"report_{start}_to_{end}.html"
    if input_path.is_dir():
        return input_path / filename
    return input_path.parent / filename


def summary_value(sample: Sample, key: str, default: float = 0.0) -> float:
    return float(sample.raw.get("SUMMARY", {}).get(key, default) or default)


def safe_mean(values: list[float]) -> float:
    return statistics.fmean(values) if values else 0.0


def safe_max(values: list[float]) -> float:
    return max(values) if values else 0.0


def safe_max_optional(values: list[float | None]) -> float:
    filtered = [value for value in values if value is not None]
    return max(filtered) if filtered else 0.0


def present_values(values: list[float | None]) -> list[float]:
    return [value for value in values if value is not None]


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip()).strip("-").lower()
    return slug or "section"


def format_number(value: float, digits: int = 2) -> str:
    return f"{value:,.{digits}f}"


def format_compact(value: float) -> str:
    abs_value = abs(value)
    if abs_value >= 1_000_000_000:
        return f"{value / 1_000_000_000:.2f}B"
    if abs_value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if abs_value >= 1_000:
        return f"{value / 1_000:.2f}K"
    return f"{value:.2f}"


def format_gb_from_kb(value: float) -> str:
    return f"{value / KB_PER_GB:.2f} GB"


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    idx = (len(ordered) - 1) * p
    low = math.floor(idx)
    high = math.ceil(idx)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (idx - low)


def infer_slot_seconds(samples: list[Sample]) -> int:
    deltas = [
        int((current.timestamp - previous.timestamp).total_seconds())
        for previous, current in zip(samples, samples[1:])
        if current.timestamp > previous.timestamp
    ]
    if not deltas:
        return 60
    # CHM samples often have small timestamp jitter. Use a minute-scale cadence
    # instead of the raw GCD so charts remain readable while still exposing gaps.
    return max(5, round(min(deltas) / 5) * 5)


def build_sample_slots(samples: list[Sample], slot_seconds: int) -> tuple[list[datetime], dict[datetime, Sample]]:
    start = samples[0].timestamp
    end = samples[-1].timestamp
    total_slots = int((end - start).total_seconds() // slot_seconds) + 1
    slots = [start + timedelta(seconds=index * slot_seconds) for index in range(total_slots)]
    tolerance = max(5.0, slot_seconds / 2)
    sample_map: dict[datetime, Sample] = {}
    slot_distance: dict[datetime, float] = {}
    for sample in samples:
        offset_seconds = (sample.timestamp - start).total_seconds()
        slot_index = round(offset_seconds / slot_seconds)
        if slot_index < 0 or slot_index >= total_slots:
            continue
        slot = slots[slot_index]
        distance = abs((sample.timestamp - slot).total_seconds())
        if distance > tolerance:
            continue
        existing_distance = slot_distance.get(slot)
        if existing_distance is None or distance < existing_distance:
            sample_map[slot] = sample
            slot_distance[slot] = distance
    return slots, sample_map


def collect_timeseries(slots: list[datetime], sample_map: dict[datetime, Sample], samples: list[Sample]) -> dict[str, list[float | None]]:
    phys_total = summary_value(samples[0], "physmemtotal[KB]", 1.0)
    swap_total = summary_value(samples[0], "swaptotal[KB]", 1.0)

    data = {
        "cpu_usage": [],
        "cpu_user": [],
        "cpu_system": [],
        "cpu_iowait": [],
        "mem_used_pct": [],
        "mem_available_gb": [],
        "buffer_cache_gb": [],
        "swap_used_pct": [],
        "io_read_mb": [],
        "io_write_mb": [],
        "io_ops": [],
        "net_read_mb": [],
        "net_write_mb": [],
        "load1": [],
        "load5": [],
        "load15": [],
        "fds": [],
        "proc_on_cpu": [],
    }

    for slot in slots:
        sample = sample_map.get(slot)
        if sample is None:
            for values in data.values():
                values.append(None)
            continue
        phys_free = summary_value(sample, "physmemfree[KB]")
        mem_avl = summary_value(sample, "memavl[KB]")
        buffer_cache = summary_value(sample, "buffer&cache[KB]")
        swap_free = summary_value(sample, "swapfree[KB]")

        data["cpu_usage"].append(summary_value(sample, "CpuUsage[%]"))
        data["cpu_user"].append(summary_value(sample, "CpuUser[%]"))
        data["cpu_system"].append(summary_value(sample, "CpuSystem[%]"))
        data["cpu_iowait"].append(summary_value(sample, "CpuIowait[%]"))
        data["mem_used_pct"].append(max(0.0, (phys_total - phys_free) * 100.0 / phys_total))
        data["mem_available_gb"].append(mem_avl / KB_PER_GB)
        data["buffer_cache_gb"].append(buffer_cache / KB_PER_GB)
        data["swap_used_pct"].append(max(0.0, (swap_total - swap_free) * 100.0 / swap_total))
        data["io_read_mb"].append(summary_value(sample, "ior[KB/S]") / 1024.0)
        data["io_write_mb"].append(summary_value(sample, "iow[KB/S]") / 1024.0)
        data["io_ops"].append(summary_value(sample, "ios[#/S]"))
        data["net_read_mb"].append(summary_value(sample, "netr[KB/S]") / 1024.0)
        data["net_write_mb"].append(summary_value(sample, "netw[KB/S]") / 1024.0)
        data["load1"].append(summary_value(sample, "loadavg1"))
        data["load5"].append(summary_value(sample, "loadavg5"))
        data["load15"].append(summary_value(sample, "loadavg15"))
        data["fds"].append(summary_value(sample, "#fds"))
        data["proc_on_cpu"].append(summary_value(sample, "#procsoncpus"))

    return data


def collect_cpu_heatmap(slots: list[datetime], sample_map: dict[datetime, Sample], samples: list[Sample]) -> tuple[list[int], list[list[float | None]]]:
    cpu_ids = sorted({int(row[0]) for sample in samples for row in sample.raw.get("CPUS", {}).get("CPU_DATA", [])})
    by_cpu: dict[int, list[float | None]] = {cpu_id: [] for cpu_id in cpu_ids}
    for slot in slots:
        sample = sample_map.get(slot)
        cpu_usage = {}
        if sample is not None:
            for row in sample.raw.get("CPUS", {}).get("CPU_DATA", []):
                cpu_id = int(row[0])
                cpu_usage[cpu_id] = float(row[4])
        for cpu_id in cpu_ids:
            by_cpu[cpu_id].append(cpu_usage.get(cpu_id))
    return cpu_ids, [by_cpu[cpu_id] for cpu_id in cpu_ids]


def collect_top_nics(samples: list[Sample], limit: int = 8) -> list[dict[str, Any]]:
    stats: dict[str, dict[str, float]] = defaultdict(lambda: {"eff": 0.0, "rx": 0.0, "tx": 0.0, "count": 0.0})
    for sample in samples:
        for row in sample.raw.get("NICS", {}).get("NIC_DATA", []):
            name = str(row[0])
            stats[name]["rx"] += float(row[1])
            stats[name]["tx"] += float(row[2])
            stats[name]["eff"] += float(row[3])
            stats[name]["count"] += 1.0
    rows = []
    for name, item in stats.items():
        count = item["count"] or 1.0
        rows.append(
            {
                "name": name,
                "rx_mb": item["rx"] / count / 1024.0,
                "tx_mb": item["tx"] / count / 1024.0,
                "eff_mb": item["eff"] / count / 1024.0,
            }
        )
    rows.sort(key=lambda item: item["eff_mb"], reverse=True)
    return rows[:limit]


def collect_top_disks(samples: list[Sample], limit: int = 10) -> list[dict[str, Any]]:
    stats: dict[str, dict[str, float]] = defaultdict(
        lambda: {"read": 0.0, "write": 0.0, "ops": 0.0, "wait": 0.0, "count": 0.0}
    )
    for sample in samples:
        for row in sample.raw.get("DISKS", {}).get("DISK_DATA", []):
            name = str(row[0])
            stats[name]["read"] += float(row[1])
            stats[name]["write"] += float(row[2])
            stats[name]["ops"] += float(row[3])
            stats[name]["wait"] += float(row[5])
            stats[name]["count"] += 1.0
    rows = []
    for name, item in stats.items():
        count = item["count"] or 1.0
        rows.append(
            {
                "name": name,
                "read_mb": item["read"] / count / 1024.0,
                "write_mb": item["write"] / count / 1024.0,
                "ops": item["ops"] / count,
                "wait_ms": item["wait"] / count,
            }
        )
    rows.sort(key=lambda item: item["read_mb"] + item["write_mb"], reverse=True)
    return rows[:limit]


def collect_process_aggregate(
    slots: list[datetime], sample_map: dict[datetime, Sample], samples: list[Sample]
) -> dict[str, dict[str, list[float | None]]]:
    labels = {
        f"{sid}/{category}"
        for sample in samples
        for sid, categories in sample.raw.get("SUMMARY", {}).get("PROCESS_AGGREGATE", {}).items()
        if sid != "HEADER"
        for category in categories
    }
    series: dict[str, dict[str, list[float | None]]] = {}
    for label in labels:
        series[label] = {"cpu": [], "priv_mem_gb": [], "processes": [], "iow_mb": []}
    for slot in slots:
        sample = sample_map.get(slot)
        aggregate = sample.raw.get("SUMMARY", {}).get("PROCESS_AGGREGATE", {}) if sample else {}
        current = {}
        for sid, categories in aggregate.items():
            if sid == "HEADER":
                continue
            for category, values in categories.items():
                current[f"{sid}/{category}"] = values
        for label in labels:
            target = series[label]
            values = current.get(label)
            if values is None:
                target["cpu"].append(None)
                target["priv_mem_gb"].append(None)
                target["processes"].append(None)
                target["iow_mb"].append(None)
            else:
                target["cpu"].append(float(values[0]))
                target["priv_mem_gb"].append(float(values[1]) / KB_PER_GB)
                target["processes"].append(float(values[5]))
                target["iow_mb"].append(float(values[7]) / 1024.0)
    return series


def collect_top_processes(samples: list[Sample], limit: int = 15) -> list[dict[str, Any]]:
    stats: dict[str, dict[str, float]] = defaultdict(
        lambda: {"max_cpu": 0.0, "avg_cpu": 0.0, "max_mem_kb": 0.0, "count": 0.0}
    )
    for sample in samples:
        for row in sample.raw.get("PROCESS", {}).get("PROC_DATA", []):
            if len(row) < 9:
                continue
            name = str(row[0])
            cpu = float(row[5])
            private_mem_kb = float(row[8])
            stats[name]["max_cpu"] = max(stats[name]["max_cpu"], cpu)
            stats[name]["avg_cpu"] += cpu
            stats[name]["max_mem_kb"] = max(stats[name]["max_mem_kb"], private_mem_kb)
            stats[name]["count"] += 1.0
    rows = []
    for name, item in stats.items():
        count = item["count"] or 1.0
        rows.append(
            {
                "name": name,
                "max_cpu": item["max_cpu"],
                "avg_cpu": item["avg_cpu"] / count,
                "max_mem_gb": item["max_mem_kb"] / KB_PER_GB,
            }
        )
    rows.sort(key=lambda item: (item["max_cpu"], item["avg_cpu"]), reverse=True)
    return rows[:limit]


def collect_summary_metric_series(
    slots: list[datetime], sample_map: dict[datetime, Sample], samples: list[Sample]
) -> dict[str, list[float | None]]:
    metric_keys = sorted(
        {
            key
            for sample in samples
            for key, value in sample.raw.get("SUMMARY", {}).items()
            if isinstance(value, (int, float)) and key != "PROCESS_AGGREGATE"
        }
    )
    series = {key: [] for key in metric_keys}
    for slot in slots:
        sample = sample_map.get(slot)
        summary = sample.raw.get("SUMMARY", {}) if sample else {}
        for key in metric_keys:
            value = summary.get(key)
            series[key].append(float(value) if isinstance(value, (int, float)) else None)
    return series


def classify_summary_metric(key: str) -> str:
    explicit_categories = {
        "CPU与负载": {
            "CpuIowait[%]",
            "CpuNice[%]",
            "CpuSteal[%]",
            "CpuSystem[%]",
            "CpuUsage[%]",
            "CpuUser[%]",
            "cpuq",
            "loadavg1",
            "loadavg5",
            "loadavg15",
        },
        "内存": {
            "buffer&cache[KB]",
            "buffer[KB]",
            "cache[KB]",
            "hugepagefree",
            "hugepagesize",
            "hugepagetotal",
            "memavl[KB]",
            "pagecache[KB]",
            "physmemfree[KB]",
            "physmemtotal[KB]",
            "shmem[KB]",
            "slabreclaim[KB]",
            "swapfree[KB]",
            "swaptotal[KB]",
        },
        "磁盘与分页": {
            "ior[KB/S]",
            "iow[KB/S]",
            "ios[#/S]",
            "pgin[#/S]",
            "pgout[#/S]",
            "swpin[KB/S]",
            "swpout[KB/S]",
        },
        "网络": {
            "netr[KB/S]",
            "netw[KB/S]",
            "#nicErrors",
        },
        "进程与文件": {
            "#fds",
            "#sysfdlimits",
            "#procs",
            "#proc_blocked",
            "#procsoncpus",
            "#rtprocs",
            "#rtprocsoncpu",
        },
        "系统与中断": {
            "#ctxswtch",
            "#intr",
        },
        "容量与配置": {
            "#Disks",
            "#nfs",
            "#nics",
            "#cores",
            "#pcpus",
            "#vcpus",
        },
    }

    for category, keys in explicit_categories.items():
        if key in keys:
            return category

    lowered = key.lower()
    if "mem" in lowered or "swap" in lowered or "cache" in lowered or "buffer" in lowered or "hugepage" in lowered or "slab" in lowered or "shmem" in lowered or "pagecache" in lowered:
        return "内存"
    if lowered.startswith("io") or lowered.startswith("pg") or lowered.startswith("swp"):
        return "磁盘与分页"
    if lowered.startswith("net") or "nic" in lowered:
        return "网络"
    if "proc" in lowered or "fd" in lowered:
        return "进程与文件"
    if "ctx" in lowered or "intr" in lowered:
        return "系统与中断"
    if "cpu" in lowered or lowered.startswith("loadavg") or key == "cpuq":
        return "CPU与负载"
    if key.startswith("#"):
        return "容量与配置"
    return "其他"


def summarize_metric(values: list[float | None]) -> str:
    present = present_values(values)
    if not present:
        return "无数据"
    return f"avg {safe_mean(present):.2f} | max {safe_max(present):.2f}"


def metric_helper_text(metric_name: str) -> str:
    helpers = {
        "#Disks": "主机识别到的磁盘设备数量，用于理解 I/O 视图覆盖范围。",
        "#cores": "物理 CPU 核心数，反映机器的基础算力规模。",
        "#ctxswtch": "累计上下文切换次数。增长快通常说明线程切换频繁或调度压力较高。",
        "#fds": "当前已打开文件描述符数量，可用于排查句柄压力或泄漏。",
        "#intr": "累计中断次数，用于观察中断负载和系统活跃度。",
        "#nfs": "挂载的 NFS 文件系统数量。",
        "#nicErrors": "网卡错误计数或错误速率，异常升高通常意味着网络链路或配置问题。",
        "#nics": "网卡数量。",
        "#pcpus": "物理 CPU 插槽或物理处理器数量。",
        "#proc_blocked": "阻塞态进程数量，升高通常表示等待 I/O、锁或内核资源。",
        "#procs": "系统进程总数。",
        "#procsoncpus": "当前正在 CPU 上运行的进程或线程数量，可用于观察并发执行程度。",
        "#rtprocs": "实时优先级进程数量。",
        "#rtprocsoncpu": "当前运行在 CPU 上的实时进程数量。",
        "#sysfdlimits": "系统级文件描述符上限。",
        "#vcpus": "逻辑 CPU 数量，包含超线程后的可调度核数。",
        "CpuIowait[%]": "CPU 等待 I/O 完成所占百分比。高值通常说明存储或网络等待较重。",
        "CpuNice[%]": "低优先级用户态任务占用 CPU 的比例。",
        "CpuSteal[%]": "虚拟化环境中被宿主机抢占的 CPU 百分比。",
        "CpuSystem[%]": "内核态 CPU 使用率。",
        "CpuUsage[%]": "总体 CPU 使用率，是主机忙碌程度的核心指标。",
        "CpuUser[%]": "用户态 CPU 使用率。",
        "buffer&cache[KB]": "Linux 页缓存和 buffer 占用内存总量，反映文件缓存规模。",
        "buffer[KB]": "块设备 buffer 使用内存。",
        "cache[KB]": "页缓存使用内存，通常用于加速文件读取。",
        "cpuq": "CPU 运行队列长度，越高表示等待 CPU 的任务越多。",
        "hugepagefree": "空闲 HugePage 数量。",
        "hugepagesize": "HugePage 单页大小。",
        "hugepagetotal": "HugePage 总页数，常用于 Oracle SGA 等大页配置检查。",
        "ior[KB/S]": "磁盘读取吞吐量，单位 KB/s。",
        "ios[#/S]": "每秒 I/O 操作次数，可用于观察 IOPS 压力。",
        "iow[KB/S]": "磁盘写入吞吐量，单位 KB/s。",
        "loadavg1": "1 分钟平均负载。",
        "loadavg5": "5 分钟平均负载。",
        "loadavg15": "15 分钟平均负载，用于判断中长期负载水平。",
        "memavl[KB]": "内核估算的可用内存，不需要回收即可分配给新进程。",
        "netr[KB/S]": "网络接收吞吐量，单位 KB/s。",
        "netw[KB/S]": "网络发送吞吐量，单位 KB/s。",
        "pagecache[KB]": "页缓存占用内存。",
        "pgin[#/S]": "每秒分页调入次数。",
        "pgout[#/S]": "每秒分页调出次数。",
        "physmemfree[KB]": "空闲物理内存。",
        "physmemtotal[KB]": "总物理内存。",
        "shmem[KB]": "共享内存占用，Oracle 等数据库通常会大量使用。",
        "slabreclaim[KB]": "可回收 slab 内存，用于内核对象缓存。",
        "swapfree[KB]": "空闲 swap 空间。",
        "swaptotal[KB]": "总 swap 空间。",
        "swpin[KB/S]": "从 swap 读回内存的速率。持续升高通常意味着内存压力。",
        "swpout[KB/S]": "写入 swap 的速率。持续升高通常意味着内存不足或回收活跃。",
    }
    if metric_name in helpers:
        return helpers[metric_name]
    return f"该指标来自 SUMMARY 字段 `{metric_name}`，用于补充观察该主机在对应维度上的时序变化。"


def render_metric_card(
    metric_name: str,
    values: list[float | None],
    labels: list[str],
    connect_gap_slots: int,
) -> str:
    return (
        '<div class="metric-card">'
        f'<div class="metric-name">{html.escape(metric_name)}</div>'
        f'<div class="metric-helper">{html.escape(metric_helper_text(metric_name))}</div>'
        f'<div class="metric-stat">{html.escape(summarize_metric(values))}</div>'
        f'{svg_line_chart({metric_name: values}, labels, width=560, height=180, y_label=metric_name, connect_gap_slots=connect_gap_slots)}'
        "</div>"
    )


def render_metric_sections(
    metric_series: dict[str, list[float | None]],
    labels: list[str],
    connect_gap_slots: int,
) -> str:
    categories: dict[str, list[str]] = defaultdict(list)
    for key in metric_series:
        categories[classify_summary_metric(key)].append(key)

    ordered_categories = [
        category
        for category in ["CPU与负载", "内存", "磁盘与分页", "网络", "进程与文件", "系统与中断", "容量与配置", "其他"]
        if category in categories
    ]
    menu = []
    sections = []
    first = True
    for index, category in enumerate(ordered_categories):
        section_id = f"metric-section-{index}"
        menu.append(
            f'<button class="menu-button{" active" if first else ""}" data-target="{section_id}">{html.escape(category)}</button>'
        )
        cards = "".join(
            render_metric_card(metric, metric_series[metric], labels, connect_gap_slots)
            for metric in sorted(categories[category])
        )
        sections.append(
            f'<div id="{section_id}" class="metric-section{" active" if first else ""}">'
            f'<div class="metric-grid">{cards}</div>'
            "</div>"
        )
        first = False
    return (
        '<div class="metric-menu">' + "".join(menu) + "</div>"
        + "".join(sections)
    )


def card(title: str, value: str, detail: str) -> str:
    return (
        '<div class="card">'
        f"<div class=\"card-title\">{html.escape(title)}</div>"
        f"<div class=\"card-value\">{html.escape(value)}</div>"
        f"<div class=\"card-detail\">{html.escape(detail)}</div>"
        "</div>"
    )


def svg_line_chart(
    series_map: dict[str, list[float | None]],
    labels: list[str],
    width: int = 920,
    height: int = 280,
    y_label: str = "",
    connect_gap_slots: int = 0,
) -> str:
    colors = ["#1d4ed8", "#ea580c", "#059669", "#7c3aed", "#db2777", "#0891b2"]
    left = 56
    top = 18
    right = 16
    bottom = 34
    plot_w = width - left - right
    plot_h = height - top - bottom

    all_values = [value for values in series_map.values() for value in values if value is not None]
    max_y = safe_max(all_values)
    min_y = min(all_values) if all_values else 0.0
    if max_y == min_y:
        max_y = min_y + 1.0

    def x_for(index: int) -> float:
        return left if len(labels) == 1 else left + plot_w * index / (len(labels) - 1)

    def y_for(value: float) -> float:
        ratio = (value - min_y) / (max_y - min_y)
        return top + plot_h - ratio * plot_h

    parts = [
        f'<svg viewBox="0 0 {width} {height}" xmlns="{SVG_NS}" role="img" aria-label="{html.escape(y_label)} chart">'
    ]

    for step in range(5):
        y = top + plot_h * step / 4
        value = max_y - (max_y - min_y) * step / 4
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" class="grid"/>')
        parts.append(f'<text x="{left-8}" y="{y+4:.1f}" class="axis-text axis-left">{html.escape(format_compact(value))}</text>')

    x_tick_count = min(8, len(labels))
    for i in range(x_tick_count):
        idx = 0 if x_tick_count == 1 else round(i * (len(labels) - 1) / (x_tick_count - 1))
        x = x_for(idx)
        parts.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top+plot_h}" class="grid-soft"/>')
        parts.append(f'<text x="{x:.1f}" y="{height-10}" class="axis-text axis-center">{html.escape(labels[idx])}</text>')

    if labels:
        slot_width = plot_w / max(len(labels), 1)
        for i, label in enumerate(labels):
            x_left = left if len(labels) == 1 else left + slot_width * i
            tooltip_lines = [f"时间: {label}"]
            for series_name, values in series_map.items():
                value = values[i]
                tooltip_lines.append(
                    f"{series_name}: {'缺测' if value is None else f'{value:.2f}'}"
                )
            tooltip = "&#10;".join(html.escape(line) for line in tooltip_lines)
            parts.append(
                f'<rect x="{x_left:.1f}" y="{top}" width="{max(slot_width, 6):.1f}" height="{plot_h:.1f}" fill="transparent" class="hover-band">'
                f"<title>{tooltip}</title></rect>"
            )

    for idx, (name, values) in enumerate(series_map.items()):
        segment: list[str] = []
        dots: list[tuple[float, float]] = []
        gap_count = 0
        for i, value in enumerate(values):
            if value is None:
                gap_count += 1
                if gap_count > connect_gap_slots:
                    if len(segment) >= 2:
                        parts.append(
                            f'<polyline points="{" ".join(segment)}" fill="none" stroke="{colors[idx % len(colors)]}" stroke-width="2.5"/>'
                        )
                    elif len(segment) == 1:
                        x_str, y_str = segment[0].split(",")
                        dots.append((float(x_str), float(y_str)))
                    segment = []
                continue
            gap_count = 0
            segment.append(f"{x_for(i):.1f},{y_for(value):.1f}")
        if len(segment) >= 2:
            parts.append(
                f'<polyline points="{" ".join(segment)}" fill="none" stroke="{colors[idx % len(colors)]}" stroke-width="2.5"/>'
            )
        elif len(segment) == 1:
            x_str, y_str = segment[0].split(",")
            dots.append((float(x_str), float(y_str)))
        for x, y in dots:
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{colors[idx % len(colors)]}"/>')

    parts.append("</svg>")

    legend = "".join(
        f'<span class="legend-item"><span class="legend-swatch" style="background:{colors[idx % len(colors)]}"></span>{html.escape(name)}</span>'
        for idx, name in enumerate(series_map)
    )
    return f"<div class=\"chart-block\">{''.join(parts)}<div class=\"legend\">{legend}</div></div>"


def svg_bar_chart(
    rows: list[dict[str, Any]],
    label_key: str,
    value_keys: list[tuple[str, str]],
    width: int = 920,
    height: int = 320,
) -> str:
    colors = ["#1d4ed8", "#ea580c", "#059669", "#7c3aed"]
    left = 180
    top = 24
    right = 24
    bottom = 24
    plot_w = width - left - right
    plot_h = height - top - bottom
    bar_group_height = plot_h / max(len(rows), 1)
    max_value = safe_max([row[key] for row in rows for key, _ in value_keys]) or 1.0

    parts = [f'<svg viewBox="0 0 {width} {height}" xmlns="{SVG_NS}" role="img">']
    for i in range(5):
        x = left + plot_w * i / 4
        parts.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{height-bottom}" class="grid"/>')
        parts.append(f'<text x="{x:.1f}" y="{height-6}" class="axis-text axis-center">{html.escape(format_compact(max_value * i / 4))}</text>')
    for row_idx, row in enumerate(rows):
        y0 = top + row_idx * bar_group_height + 6
        parts.append(
            f'<text x="{left-10}" y="{y0 + bar_group_height / 2:.1f}" class="axis-text axis-left">{html.escape(str(row[label_key]))}</text>'
        )
        for series_idx, (key, label) in enumerate(value_keys):
            bar_h = (bar_group_height - 12) / len(value_keys)
            y = y0 + series_idx * bar_h
            w = plot_w * float(row[key]) / max_value
            parts.append(
                f'<rect x="{left}" y="{y:.1f}" width="{w:.1f}" height="{max(6.0, bar_h - 4):.1f}" fill="{colors[series_idx % len(colors)]}" rx="4"/>'
            )
            parts.append(
                f'<text x="{left + w + 6:.1f}" y="{y + max(6.0, bar_h - 4) / 2 + 4:.1f}" class="axis-text">{html.escape(f"{label}: {row[key]:.2f}")}</text>'
            )
    parts.append("</svg>")
    legend = "".join(
        f'<span class="legend-item"><span class="legend-swatch" style="background:{colors[idx % len(colors)]}"></span>{html.escape(label)}</span>'
        for idx, (_, label) in enumerate(value_keys)
    )
    return f"<div class=\"chart-block\">{''.join(parts)}<div class=\"legend\">{legend}</div></div>"


def svg_heatmap(cpu_ids: list[int], matrix: list[list[float | None]], labels: list[str]) -> str:
    cell_w = 10
    cell_h = 10
    left = 58
    top = 28
    width = left + len(labels) * cell_w + 20
    height = top + len(cpu_ids) * cell_h + 30

    def color_for(value: float | None) -> str:
        if value is None:
            return "#d1d5db"
        ratio = max(0.0, min(1.0, value / 100.0))
        if ratio < 0.5:
            r1, g1, b1 = (232, 245, 233)
            r2, g2, b2 = (251, 191, 36)
            local = ratio / 0.5
        else:
            r1, g1, b1 = (251, 191, 36)
            r2, g2, b2 = (220, 38, 38)
            local = (ratio - 0.5) / 0.5
        r = round(r1 + (r2 - r1) * local)
        g = round(g1 + (g2 - g1) * local)
        b = round(b1 + (b2 - b1) * local)
        return f"rgb({r},{g},{b})"

    parts = [f'<svg viewBox="0 0 {width} {height}" xmlns="{SVG_NS}" role="img">']
    x_tick_count = min(8, len(labels))
    for i in range(x_tick_count):
        idx = 0 if x_tick_count == 1 else round(i * (len(labels) - 1) / (x_tick_count - 1))
        x = left + idx * cell_w
        parts.append(f'<text x="{x:.1f}" y="18" class="axis-text axis-center">{html.escape(labels[idx])}</text>')
    y_tick_step = max(1, len(cpu_ids) // 12)
    for row_idx, cpu_id in enumerate(cpu_ids):
        if row_idx % y_tick_step == 0:
            parts.append(
                f'<text x="{left-8}" y="{top + row_idx * cell_h + 8:.1f}" class="axis-text axis-left">CPU {cpu_id}</text>'
            )
        for col_idx, value in enumerate(matrix[row_idx]):
            x = left + col_idx * cell_w
            y = top + row_idx * cell_h
            title = f"CPU {cpu_id} | {labels[col_idx]} | missing" if value is None else f"CPU {cpu_id} | {labels[col_idx]} | {value:.2f}%"
            parts.append(
                f'<rect x="{x}" y="{y}" width="{cell_w-1}" height="{cell_h-1}" fill="{color_for(value)}">'
                f"<title>{html.escape(title)}</title></rect>"
            )
    parts.append("</svg>")
    return (
        '<div class="chart-block">'
        + "".join(parts)
        + '<div class="legend heatmap-legend"><span>低负载</span><div class="heat-gradient"></div><span>高负载</span><span class="legend-item"><span class="legend-swatch" style="background:#d1d5db"></span>缺测</span></div>'
        + "</div>"
    )


def build_top_table(rows: list[dict[str, Any]], columns: list[tuple[str, str, str]]) -> str:
    header = "".join(f"<th>{html.escape(title)}</th>" for _, title, _ in columns)
    body_rows = []
    for row in rows:
        cells = []
        for key, _, fmt in columns:
            value = row[key]
            if fmt == "pct":
                text = f"{value:.2f}%"
            elif fmt == "gb":
                text = f"{value:.2f} GB"
            else:
                text = f"{value:.2f}" if isinstance(value, float) else str(value)
            cells.append(f"<td>{html.escape(text)}</td>")
        body_rows.append("<tr>" + "".join(cells) + "</tr>")
    return (
        '<div class="table-wrap"><table><thead><tr>'
        + header
        + "</tr></thead><tbody>"
        + "".join(body_rows)
        + "</tbody></table></div>"
    )


def render_report(
    input_path: Path,
    samples: list[Sample],
    source_files: list[Path],
    slot_seconds_override: int | None = None,
) -> str:
    hostname = samples[0].raw.get("HOSTNAME", "-")
    auto_interval = slot_seconds_override is None
    native_slot_seconds = infer_slot_seconds(samples)
    slot_seconds = slot_seconds_override if slot_seconds_override is not None else native_slot_seconds
    slots, sample_map = build_sample_slots(samples, slot_seconds)
    connect_gap_slots = max(0, math.ceil(native_slot_seconds / slot_seconds) - 1)
    labels = [slot.strftime("%H:%M:%S") for slot in slots]
    ts = collect_timeseries(slots, sample_map, samples)
    summary_metric_series = collect_summary_metric_series(slots, sample_map, samples)
    cpu_ids, cpu_matrix = collect_cpu_heatmap(slots, sample_map, samples)
    top_nics = collect_top_nics(samples)
    top_disks = collect_top_disks(samples)
    proc_aggr = collect_process_aggregate(slots, sample_map, samples)
    top_processes = collect_top_processes(samples)
    missing_slots = len(slots) - len(samples)
    cpu_usage_values = present_values(ts["cpu_usage"])
    mem_used_values = present_values(ts["mem_used_pct"])
    mem_available_values = present_values(ts["mem_available_gb"])
    net_read_values = present_values(ts["net_read_mb"])
    net_write_values = present_values(ts["net_write_mb"])
    io_write_values = present_values(ts["io_write_mb"])
    io_ops_values = present_values(ts["io_ops"])
    fds_values = present_values(ts["fds"])
    proc_on_cpu_values = present_values(ts["proc_on_cpu"])

    summary_cards = [
        card(
            "主机与样本",
            f"{hostname} / {len(samples)}",
            f"{samples[0].timestamp.strftime('%Y-%m-%d %H:%M:%S')} 到 {samples[-1].timestamp.strftime('%H:%M:%S')}，时间槽 {len(slots)}",
        ),
        card(
            "输入文件",
            str(len(source_files)),
            f"来源 {source_files[0].name} 到 {source_files[-1].name}" if len(source_files) > 1 else f"来源 {source_files[0].name}",
        ),
        card(
            "CPU 使用率",
            f"{safe_mean(cpu_usage_values):.2f}%",
            f"峰值 {safe_max(cpu_usage_values):.2f}%，P95 {percentile(cpu_usage_values, 0.95):.2f}%",
        ),
        card(
            "内存占用",
            f"{safe_mean(mem_used_values):.2f}%",
            f"可用内存最低 {min(mem_available_values):.2f} GB",
        ),
        card(
            "网络吞吐",
            f"{safe_max(net_read_values):.2f} MB/s",
            f"写峰值 {safe_max(net_write_values):.2f} MB/s",
        ),
        card(
            "磁盘写入",
            f"{safe_mean(io_write_values):.2f} MB/s",
            f"IOPS 峰值 {safe_max(io_ops_values):.0f}",
        ),
        card(
            "文件描述符",
            format_compact(safe_max(fds_values)),
            f"运行中 CPU 上进程峰值 {safe_max(proc_on_cpu_values):.0f}",
        ),
        card(
            "时间轴间隔",
            format_interval_label(slot_seconds, auto_interval),
            f"缺测槽位 {missing_slots}，图中会显示为空白/灰色",
        ),
    ]

    top_proc_aggr_cpu = sorted(proc_aggr.items(), key=lambda item: safe_max_optional(item[1]["cpu"]), reverse=True)[:5]
    top_proc_aggr_mem = sorted(proc_aggr.items(), key=lambda item: safe_max_optional(item[1]["priv_mem_gb"]), reverse=True)[:5]

    cpu_chart = svg_line_chart(
        {
            "CPU总使用率": ts["cpu_usage"],
            "User": ts["cpu_user"],
            "System": ts["cpu_system"],
            "Iowait": ts["cpu_iowait"],
        },
        labels,
        y_label="CPU",
        connect_gap_slots=connect_gap_slots,
    )
    mem_chart = svg_line_chart(
        {
            "内存使用率": ts["mem_used_pct"],
            "可用内存(GB)": ts["mem_available_gb"],
            "缓存(GB)": ts["buffer_cache_gb"],
            "Swap使用率": ts["swap_used_pct"],
        },
        labels,
        y_label="Memory",
        connect_gap_slots=connect_gap_slots,
    )
    io_chart = svg_line_chart(
        {
            "磁盘读(MB/s)": ts["io_read_mb"],
            "磁盘写(MB/s)": ts["io_write_mb"],
            "网络入(MB/s)": ts["net_read_mb"],
            "网络出(MB/s)": ts["net_write_mb"],
        },
        labels,
        y_label="I/O",
        connect_gap_slots=connect_gap_slots,
    )
    load_chart = svg_line_chart(
        {
            "loadavg1": ts["load1"],
            "loadavg5": ts["load5"],
            "loadavg15": ts["load15"],
            "#procsoncpus": ts["proc_on_cpu"],
        },
        labels,
        y_label="Load",
        connect_gap_slots=connect_gap_slots,
    )

    proc_cpu_series = {name: values["cpu"] for name, values in top_proc_aggr_cpu}
    proc_mem_series = {name: values["priv_mem_gb"] for name, values in top_proc_aggr_mem}
    metric_sections_html = render_metric_sections(summary_metric_series, labels, connect_gap_slots)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>CHM Log Report - {html.escape(input_path.name)}</title>
  <style>
    :root {{
      --bg: #f4f7fb;
      --panel: #ffffff;
      --ink: #10233b;
      --subtle: #5f6f82;
      --line: #d8e1ea;
      --accent: #1d4ed8;
      --grid: #d8e1ea;
      --grid-soft: #eef3f7;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: "SF Pro Text","PingFang SC","Segoe UI",sans-serif;
      background:
        radial-gradient(circle at top left, rgba(29,78,216,0.10), transparent 24%),
        radial-gradient(circle at right 10% top 20%, rgba(234,88,12,0.08), transparent 22%),
        var(--bg);
      color: var(--ink);
    }}
    .container {{
      width: min(1400px, calc(100vw - 32px));
      margin: 24px auto 48px;
    }}
    .hero {{
      background: linear-gradient(135deg, #0f172a, #143463 62%, #155e75);
      color: white;
      border-radius: 24px;
      padding: 28px;
      box-shadow: 0 22px 60px rgba(15, 23, 42, 0.20);
    }}
    .hero h1 {{
      margin: 0 0 10px;
      font-size: 30px;
      letter-spacing: -0.03em;
    }}
    .hero p {{
      margin: 0;
      max-width: 900px;
      color: rgba(255,255,255,0.82);
      line-height: 1.6;
    }}
    .cards {{
      margin-top: 18px;
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 14px;
    }}
    .card {{
      background: rgba(255,255,255,0.10);
      border: 1px solid rgba(255,255,255,0.14);
      border-radius: 18px;
      padding: 16px;
      backdrop-filter: blur(12px);
    }}
    .card-title {{
      font-size: 13px;
      color: rgba(255,255,255,0.72);
      margin-bottom: 8px;
    }}
    .card-value {{
      font-size: 28px;
      font-weight: 700;
      margin-bottom: 4px;
    }}
    .card-detail {{
      font-size: 12px;
      color: rgba(255,255,255,0.72);
      line-height: 1.5;
    }}
    section {{
      margin-top: 22px;
      background: var(--panel);
      border: 1px solid rgba(16,35,59,0.06);
      border-radius: 22px;
      padding: 20px;
      box-shadow: 0 18px 40px rgba(16,35,59,0.05);
    }}
    h2 {{
      margin: 0 0 6px;
      font-size: 22px;
      letter-spacing: -0.02em;
    }}
    .section-note {{
      margin: 0 0 14px;
      color: var(--subtle);
      line-height: 1.5;
    }}
    .grid-two {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(460px, 1fr));
      gap: 18px;
    }}
    .chart-block {{
      overflow-x: auto;
    }}
    svg {{
      width: 100%;
      height: auto;
      display: block;
      min-width: 0;
    }}
    .axis-text {{
      font-size: 11px;
      fill: #617384;
      font-family: "SF Mono","Consolas",monospace;
    }}
    .axis-left {{
      text-anchor: end;
    }}
    .axis-center {{
      text-anchor: middle;
    }}
    .grid {{
      stroke: var(--grid);
      stroke-width: 1;
    }}
    .grid-soft {{
      stroke: var(--grid-soft);
      stroke-width: 1;
    }}
    .legend {{
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      margin-top: 12px;
      color: var(--subtle);
      font-size: 12px;
    }}
    .legend-item {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }}
    .legend-swatch {{
      width: 12px;
      height: 12px;
      border-radius: 999px;
      display: inline-block;
    }}
    .heatmap-legend {{
      align-items: center;
      gap: 10px;
    }}
    .heat-gradient {{
      width: 180px;
      height: 10px;
      border-radius: 999px;
      background: linear-gradient(90deg, rgb(232,245,233), rgb(251,191,36), rgb(220,38,38));
    }}
    .table-wrap {{
      overflow-x: auto;
    }}
    .metric-menu {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-bottom: 16px;
    }}
    .menu-button {{
      border: 1px solid #cbd5e1;
      background: #f8fafc;
      color: var(--ink);
      padding: 10px 14px;
      border-radius: 999px;
      cursor: pointer;
      font-size: 13px;
      font-weight: 600;
    }}
    .menu-button.active {{
      background: #dbeafe;
      border-color: #93c5fd;
      color: #1d4ed8;
    }}
    .metric-section {{
      display: none;
    }}
    .metric-section.active {{
      display: block;
    }}
    .metric-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
      gap: 16px;
    }}
    .metric-card {{
      border: 1px solid var(--line);
      border-radius: 18px;
      padding: 14px;
      background: linear-gradient(180deg, #ffffff, #f9fbfd);
    }}
    .metric-name {{
      font-size: 14px;
      font-weight: 700;
      margin-bottom: 4px;
    }}
    .metric-helper {{
      font-size: 12px;
      color: var(--subtle);
      line-height: 1.5;
      margin-bottom: 8px;
      min-height: 36px;
    }}
    .metric-stat {{
      font-size: 12px;
      color: var(--subtle);
      margin-bottom: 10px;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 14px;
    }}
    th, td {{
      padding: 10px 12px;
      border-bottom: 1px solid var(--line);
      text-align: left;
      white-space: nowrap;
    }}
    th {{
      color: var(--subtle);
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }}
    .footer {{
      margin-top: 18px;
      color: var(--subtle);
      font-size: 13px;
      text-align: center;
    }}
    code {{
      font-family: "SF Mono","Consolas",monospace;
      background: #edf3ff;
      color: #1640a3;
      padding: 2px 6px;
      border-radius: 8px;
    }}
  </style>
</head>
<body>
  <div class="container">
    <div class="hero">
      <h1>Oracle CHM 数据可视化报告</h1>
      <p>输入路径 <code>{html.escape(str(input_path))}</code>。目录模式会逐个读取 <code>.log</code> 文件并合并为一个整体报告。报告聚焦主机总览、CPU 热度、内存与 I/O 趋势、网络/磁盘热点以及 Oracle 进程聚合视角，适合快速判断负载峰值和资源瓶颈。</p>
      <div class="cards">{''.join(summary_cards)}</div>
    </div>

    <section>
      <h2>总体趋势</h2>
      <p class="section-note">从主机总体视角看采样期间的 CPU、内存、I/O 和负载变化。</p>
      <div class="grid-two">
        <div><h3>CPU 组成</h3>{cpu_chart}</div>
        <div><h3>内存与 Swap</h3>{mem_chart}</div>
        <div><h3>磁盘与网络吞吐</h3>{io_chart}</div>
        <div><h3>负载与运行并发</h3>{load_chart}</div>
      </div>
    </section>

    <section>
      <h2>指标总览</h2>
      <p class="section-note">按分类浏览 <code>SUMMARY</code> 中全部数值型指标的时间变化。通过菜单切换分类，每个指标都是独立趋势图。</p>
      {metric_sections_html}
    </section>

    <section>
      <h2>CPU 热力图</h2>
      <p class="section-note">纵轴是 CPU 核心，横轴是采样时间。颜色越偏红表示该核心使用率越高，适合观察热点核是否长期集中。</p>
      {svg_heatmap(cpu_ids, cpu_matrix, labels)}
    </section>

    <section>
      <h2>Oracle 进程聚合</h2>
      <p class="section-note">来自 <code>SUMMARY.PROCESS_AGGREGATE</code> 的聚合视图，可快速对比 DB 前台、后台以及 ASM 相关角色的资源占用。</p>
      <div class="grid-two">
        <div><h3>聚合 CPU</h3>{svg_line_chart(proc_cpu_series, labels, y_label="Process Aggregate CPU", connect_gap_slots=connect_gap_slots)}</div>
        <div><h3>聚合私有内存</h3>{svg_line_chart(proc_mem_series, labels, y_label="Process Aggregate Memory", connect_gap_slots=connect_gap_slots)}</div>
      </div>
    </section>

    <section>
      <h2>网络与磁盘热点</h2>
      <p class="section-note">以下是按平均吞吐排序的网卡和磁盘设备。</p>
      <div class="grid-two">
        <div>
          <h3>Top NIC</h3>
          {svg_bar_chart(top_nics, 'name', [('rx_mb', 'RX MB/s'), ('tx_mb', 'TX MB/s'), ('eff_mb', 'Total MB/s')], height=360)}
        </div>
        <div>
          <h3>Top Disk</h3>
          {svg_bar_chart(top_disks, 'name', [('read_mb', 'Read MB/s'), ('write_mb', 'Write MB/s'), ('ops', 'IOPS')], height=400)}
        </div>
      </div>
    </section>

    <section>
      <h2>高活跃进程</h2>
      <p class="section-note">基于 <code>PROCESS.PROC_DATA</code> 聚合，按整个采样窗口内出现过的最高 CPU 使用率排序。</p>
      {build_top_table(
        top_processes,
        [
          ('name', 'Process Name', 'text'),
          ('max_cpu', 'Max CPU %', 'pct'),
          ('avg_cpu', 'Avg CPU %', 'pct'),
          ('max_mem_gb', 'Max Private Mem', 'gb'),
        ],
      )}
    </section>

    <div class="footer">Generated by <code>chm_log_visualizer.py</code></div>
  </div>
  <script>
    const buttons = Array.from(document.querySelectorAll('.menu-button'));
    const sections = Array.from(document.querySelectorAll('.metric-section'));
    for (const button of buttons) {{
      button.addEventListener('click', () => {{
        const target = button.dataset.target;
        for (const item of buttons) item.classList.toggle('active', item === button);
        for (const section of sections) section.classList.toggle('active', section.id === target);
      }});
    }}
  </script>
</body>
</html>"""


def main() -> None:
    args = parse_args()
    input_path = Path(args.input_path).expanduser().resolve()
    if not input_path.exists():
        raise SystemExit(f"Input path not found: {input_path}")
    samples, source_files = load_input_samples(input_path)
    try:
        slot_seconds_override = parse_interval_spec(args.interval)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if args.output:
        output = Path(args.output).expanduser().resolve()
    else:
        output = default_output_path(input_path, samples)
    html_report = render_report(input_path, samples, source_files, slot_seconds_override=slot_seconds_override)
    output.write_text(html_report, encoding="utf-8")
    print(f"Report written to: {output}")


if __name__ == "__main__":
    main()
