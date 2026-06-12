#!/usr/bin/env python3

import argparse
import datetime as dt
import shlex
import subprocess
import sys
from typing import Dict, List


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run 3FS ClickHouse metric reports for performance debugging."
    )
    parser.add_argument("--host", default="", help="ClickHouse host")
    parser.add_argument("--port", default="", help="ClickHouse port")
    parser.add_argument("--user", default="", help="ClickHouse user")
    parser.add_argument("--password", default="", help="ClickHouse password")
    parser.add_argument(
        "--database",
        default="3fs",
        help="ClickHouse database (default: 3fs)",
    )
    parser.add_argument(
        "--clickhouse-client-bin",
        default="clickhouse-client",
        help="clickhouse-client binary path (default: clickhouse-client)",
    )
    parser.add_argument(
        "--format",
        default="PrettyCompact",
        help="ClickHouse output format (default: PrettyCompact)",
    )
    parser.add_argument(
        "--start",
        default="",
        help='Start timestamp, e.g. "2026-06-03 18:50:00"',
    )
    parser.add_argument(
        "--end",
        default="",
        help='End timestamp, e.g. "2026-06-03 18:56:00"',
    )
    parser.add_argument(
        "--last-5-minutes",
        action="store_true",
        help="Use [now-5m, now] for the report window",
    )
    parser.add_argument(
        "--last-minutes",
        type=int,
        default=0,
        help="Use [now-N minutes, now] for the report window",
    )

    parser.add_argument("--report-1", action="store_true", help="Metric inventory in counters/distributions")
    parser.add_argument("--report-2", action="store_true", help="Throughput timeline")
    parser.add_argument("--report-3", action="store_true", help="Server-side latency breakdown")
    parser.add_argument("--report-4", action="store_true", help="Host bottleneck ranking")
    parser.add_argument("--report-5", action="store_true", help="Failures timeline")
    parser.add_argument("--report-6", action="store_true", help="Monitor collector queue health")
    parser.add_argument("--report-7", action="store_true", help="Per-disk AIO latency ranking")
    parser.add_argument("--report-8", action="store_true", help="Per-disk AIO bytes/IOPS summary")
    parser.add_argument(
        "--all",
        action="store_true",
        help="Run reports 2-8",
    )
    return parser.parse_args()


def now_utc_str() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def minutes_ago_utc_str(minutes: int) -> str:
    ts = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes)
    return ts.strftime("%Y-%m-%d %H:%M:%S")


def get_window(args: argparse.Namespace) -> Dict[str, str]:
    if args.last_5_minutes and args.last_minutes > 0:
        raise ValueError("Use only one of --last-5-minutes or --last-minutes")
    if args.last_5_minutes:
        return {"start": minutes_ago_utc_str(5), "end": now_utc_str()}
    if args.last_minutes > 0:
        return {"start": minutes_ago_utc_str(args.last_minutes), "end": now_utc_str()}
    if bool(args.start) != bool(args.end):
        raise ValueError("Please set both --start and --end, or use --last-5-minutes/--last-minutes")
    if args.start and args.end:
        return {"start": args.start, "end": args.end}
    raise ValueError("Missing time window: set --start/--end or use --last-5-minutes/--last-minutes")


def run_query(args: argparse.Namespace, title: str, query: str) -> int:
    cmd: List[str] = [args.clickhouse_client_bin]
    if args.host:
        cmd += ["--host", args.host]
    if args.port:
        cmd += ["--port", args.port]
    if args.user:
        cmd += ["--user", args.user]
    if args.password:
        cmd += ["--password", args.password]
    if args.database:
        cmd += ["--database", args.database]
    cmd += ["--format", args.format, "--query", query]

    print(f"\n===== {title} =====")
    print("Running:", " ".join(shlex.quote(c) for c in cmd[:-2]), "<query>")
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.stdout:
        print(result.stdout.rstrip())
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr.rstrip(), file=sys.stderr)
        return result.returncode
    return 0


def build_queries(start: str, end: str) -> Dict[str, str]:
    w = f"TIMESTAMP BETWEEN toDateTime('{start}') AND toDateTime('{end}')"
    return {
        "report_1_counters_inventory": f"""
SELECT metricName, count(*) AS rows, min(TIMESTAMP) AS first_ts, max(TIMESTAMP) AS last_ts
FROM counters
WHERE {w}
GROUP BY metricName
ORDER BY rows DESC
""".strip(),
        "report_1_distributions_inventory": f"""
SELECT metricName, count(*) AS rows, min(TIMESTAMP) AS first_ts, max(TIMESTAMP) AS last_ts
FROM distributions
WHERE {w}
GROUP BY metricName
ORDER BY rows DESC
""".strip(),
        "report_2_throughput_timeline": f"""
SELECT
  toDateTime(intDiv(toUnixTimestamp(TIMESTAMP), 1) * 1) AS ts,
  sumIf(val, metricName = 'storage.read.bytes') / 1073741824.0 AS read_gibps,
  sumIf(val, metricName = 'storage.write.bytes') / 1073741824.0 AS write_gibps,
  sumIf(val, metricName IN ('storage.req_write.bytes', 'storage.req_update.bytes')) / 1073741824.0 AS req_write_gibps
FROM counters
WHERE {w}
GROUP BY ts
ORDER BY ts
""".strip(),
        "report_3_latency_breakdown_us": f"""
SELECT
  toDateTime(intDiv(toUnixTimestamp(TIMESTAMP), 1) * 1) AS ts,
  metricName,
  sum(count) AS samples,
  avg(mean) / 1000.0 AS avg_us,
  avg(p50) / 1000.0 AS p50_us,
  avg(p95) / 1000.0 AS p95_us,
  avg(p99) / 1000.0 AS p99_us
FROM distributions
WHERE {w}
  AND metricName IN (
    'storage.req_read.succ_latency',
    'storage.wait_aio.succ_latency',
    'storage.wait_aio_and_post.succ_latency',
    'storage.wait_sem.succ_latency',
    'storage.wait_post.succ_latency',
    'storage.read.queue_latency'
  )
GROUP BY ts, metricName
ORDER BY ts, metricName
""".strip(),
        "report_4_host_bottleneck_ranking": f"""
SELECT
  host,
  metricName,
  sum(count) AS samples,
  avg(p95) / 1000.0 AS avg_p95_us,
  avg(p99) / 1000.0 AS avg_p99_us
FROM distributions
WHERE {w}
  AND metricName IN (
    'storage.req_read.succ_latency',
    'storage.wait_aio.succ_latency',
    'storage.wait_sem.succ_latency',
    'storage.wait_post.succ_latency',
    'storage.read.queue_latency'
  )
GROUP BY host, metricName
ORDER BY metricName, avg_p99_us DESC
""".strip(),
        "report_5_failures_timeline": f"""
SELECT
  toDateTime(intDiv(toUnixTimestamp(TIMESTAMP), 1) * 1) AS ts,
  metricName,
  sum(val) AS value
FROM counters
WHERE {w}
  AND metricName LIKE 'storage.%.fails'
GROUP BY ts, metricName
ORDER BY ts, metricName
""".strip(),
        "report_6_monitor_queue_health": f"""
SELECT
  toDateTime(intDiv(toUnixTimestamp(TIMESTAMP), 1) * 1) AS ts,
  sum(val) AS queue_delta
FROM counters
WHERE {w}
  AND metricName = 'monitor_collector.num_queueing_samples'
GROUP BY ts
ORDER BY ts
""".strip(),
        "report_7_disk_aio_latency_ranking": f"""
SELECT
  host,
  if(instance != '', instance, if(io != '', io, if(tag != '', tag, '<unknown>'))) AS disk_instance,
  metricName,
  sum(count) AS samples,
  avg(mean) / 1000.0 AS avg_us,
  avg(p95) / 1000.0 AS avg_p95_us,
  avg(p99) / 1000.0 AS avg_p99_us
FROM distributions
WHERE {w}
  AND metricName LIKE 'storage.aio_read.%latency%per_disk'
GROUP BY host, disk_instance, metricName
ORDER BY avg_p99_us DESC
""".strip(),
        "report_8_disk_aio_bytes_iops": f"""
SELECT
  host,
  if(instance != '', instance, if(io != '', io, if(tag != '', tag, '<unknown>'))) AS disk_instance,
  metricName,
  sum(val) AS value,
  if(metricName LIKE '%bytes%', sum(val) / 1073741824.0, NULL) AS value_gib
FROM counters
WHERE {w}
  AND metricName LIKE 'storage.aio_read.%per_disk'
GROUP BY host, disk_instance, metricName
ORDER BY host, disk_instance, metricName
""".strip(),
    }


def main() -> int:
    args = parse_args()
    try:
        window = get_window(args)
    except ValueError as e:
        print(f"Argument error: {e}", file=sys.stderr)
        return 2

    run_r1 = args.report_1
    run_r2 = args.report_2
    run_r3 = args.report_3
    run_r4 = args.report_4
    run_r5 = args.report_5
    run_r6 = args.report_6
    run_r7 = args.report_7
    run_r8 = args.report_8

    if args.all:
        run_r2 = run_r3 = run_r4 = run_r5 = run_r6 = run_r7 = run_r8 = True

    if not any([run_r1, run_r2, run_r3, run_r4, run_r5, run_r6, run_r7, run_r8]):
        run_r1 = True

    print(f"Using window UTC: start={window['start']}, end={window['end']}")
    queries = build_queries(window["start"], window["end"])

    failures = 0
    if run_r1:
        failures += run_query(args, "Report 1A - Inventory (counters)", queries["report_1_counters_inventory"]) != 0
        failures += run_query(args, "Report 1B - Inventory (distributions)", queries["report_1_distributions_inventory"]) != 0
    if run_r2:
        failures += run_query(args, "Report 2 - Throughput timeline", queries["report_2_throughput_timeline"]) != 0
    if run_r3:
        failures += run_query(args, "Report 3 - Latency breakdown", queries["report_3_latency_breakdown_us"]) != 0
    if run_r4:
        failures += run_query(args, "Report 4 - Host bottleneck ranking", queries["report_4_host_bottleneck_ranking"]) != 0
    if run_r5:
        failures += run_query(args, "Report 5 - Failures timeline", queries["report_5_failures_timeline"]) != 0
    if run_r6:
        failures += run_query(args, "Report 6 - Monitor queue health", queries["report_6_monitor_queue_health"]) != 0
    if run_r7:
        failures += run_query(args, "Report 7 - Per-disk AIO latency ranking", queries["report_7_disk_aio_latency_ranking"]) != 0
    if run_r8:
        failures += run_query(args, "Report 8 - Per-disk AIO bytes/IOPS summary", queries["report_8_disk_aio_bytes_iops"]) != 0

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
