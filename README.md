# CHM Log Visualizer

输入 Oracle CHM JSON 日志文件，或一个包含多个日志文件的目录，生成一个单文件 HTML 报告，展示：

- 主机 CPU、内存、磁盘、网络趋势
- 每个 CPU 核的热力图
- Oracle `PROCESS_AGGREGATE` 聚合趋势
- Top NIC / Top Disk 热点
- 采样期间高活跃进程列表

## 用法

```bash
python3 /Users/qizou/aiworkspace/chmdata-analysis/chm_log_visualizer.py \
  /Users/qizou/aiworkspace/chmdata-analysis/chmosdata_suhcdata02_2026-04-07-1300.log
```

目录模式：

```bash
python3 /Users/qizou/aiworkspace/chmdata-analysis/chm_log_visualizer.py \
  /Users/qizou/aiworkspace/chmdata-analysis
```

调整趋势图时间间隔：

```bash
python3 /Users/qizou/aiworkspace/chmdata-analysis/chm_log_visualizer.py \
  /Users/qizou/aiworkspace/chmdata-analysis/input \
  --interval 5s
```

可选示例：

```text
--interval auto
--interval 5s
--interval 15s
--interval 1m
--interval 5m
--interval 60
```

指定输出路径：

```bash
python3 /Users/qizou/aiworkspace/chmdata-analysis/chm_log_visualizer.py \
  /Users/qizou/aiworkspace/chmdata-analysis/chmosdata_suhcdata02_2026-04-07-1300.log \
  -o /Users/qizou/aiworkspace/chmdata-analysis/report.html
```

生成后直接用浏览器打开 HTML 文件即可查看。

默认输出文件名会带实际日志时间范围，例如：

```text
report_2026-04-07_13-00-05_to_2026-04-07_14-59-55.html
```

## Streamlit 交互式应用

启动：

```bash
streamlit run /Users/qizou/aiworkspace/chmdata-analysis/app.py
```

应用支持：

- 输入目录或单个日志文件
- 动态筛选主机、来源文件、时间范围
- 选择指标分类和指标
- 按 `5s/15s/30s/1m/5m/15m/auto` 调整时间粒度
- 选择 `raw/last/mean/max/min/sum` 聚合方式
- 查看指标趋势、CPU 热力图、进程明细分析和原始数据表
- 进程明细分析支持按 CPU/内存/FD/线程数看 Top N、搜索进程名、查看单进程趋势
