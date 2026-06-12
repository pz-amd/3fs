#!/usr/bin/env python3
import argparse
import datetime
import os
import re
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional


@dataclass
class ProcResult:
    proc_idx: int
    exit_code: int
    output: str
    wall_throughput_mbps: Optional[float]
    total_operations: Optional[int]


def parse_last_float(pattern: str, text: str) -> Optional[float]:
    matches = re.findall(pattern, text)
    if not matches:
        return None
    return float(matches[-1])


def parse_last_int(pattern: str, text: str) -> Optional[int]:
    matches = re.findall(pattern, text)
    if not matches:
        return None
    return int(matches[-1])


def stream_process_output(proc_idx: int, process: subprocess.Popen, lines: List[str]) -> None:
    assert process.stdout is not None
    for raw_line in process.stdout:
        line = raw_line.rstrip("\n")
        lines.append(line)
        print(f"[P{proc_idx}] {line}", flush=True)


def split_counts(total: int, n: int) -> List[int]:
    base = total // n
    rem = total % n
    return [base + (1 if i < rem else 0) for i in range(n)]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run multiple stress_cluster_benchmark.py processes in parallel."
    )
    parser.add_argument("--num-procs", type=int, required=True, help="Number of parallel processes")
    parser.add_argument(
        "--num-workers",
        type=int,
        required=True,
        help="Total workers across all processes (split evenly with remainder)",
    )
    parser.add_argument(
        "--role",
        type=str,
        required=True,
        choices=["prefill", "decode"],
        help="Benchmark role for all spawned processes",
    )
    parser.add_argument(
        "--max-requests",
        type=int,
        required=True,
        help="Requests per process (not split by wrapper)",
    )
    parser.add_argument(
        "--script",
        type=str,
        default="stress_cluster_benchmark.py",
        help="Path to stress benchmark script",
    )
    parser.add_argument(
        "--key-prefix",
        type=str,
        default="",
        help="Base key prefix for this run (auto-generated if empty)",
    )
    parser.add_argument(
        "--python-bin",
        type=str,
        default=sys.executable,
        help="Python executable to run child benchmark processes",
    )
    args, unknown_args = parser.parse_known_args()
    if args.num_procs <= 0:
        raise ValueError("--num-procs must be > 0")
    if args.num_workers <= 0:
        raise ValueError("--num-workers must be > 0")
    if args.num_workers < args.num_procs:
        raise ValueError("--num-workers must be >= --num-procs (at least 1 worker per process)")
    if args.max_requests <= 0:
        raise ValueError("--max-requests must be > 0")

    script_path = Path(args.script)
    if not script_path.exists():
        raise FileNotFoundError(f"Script not found: {script_path}")

    # Forward any unknown arguments to child processes so users can pass
    # stress_cluster_benchmark.py flags directly (with or without '--').
    child_args = list(unknown_args)
    if child_args and child_args[0] == "--":
        child_args = child_args[1:]

    # Prevent conflicts with wrapper-owned args.
    forbidden = {"--role", "--max-requests", "--key-prefix", "--num-workers"}
    for token in child_args:
        if token in forbidden:
            raise ValueError(f"Do not pass {token} in child args; wrapper manages it.")

    run_prefix = args.key_prefix.strip()
    if not run_prefix:
        if args.role == "decode":
            raise ValueError(
                "--key-prefix is required for decode runs. "
                "Use the same prefix that was used during prefill."
            )
        now = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        run_prefix = f"run_{now}_"
        print(
            f"[INFO] Auto-generated key prefix for prefill: {run_prefix}\n"
            f"[INFO] Reuse this exact prefix for decode with --key-prefix {run_prefix}",
            flush=True,
        )

    per_proc_workers = split_counts(args.num_workers, args.num_procs)
    processes: List[subprocess.Popen] = []
    output_lines: List[List[str]] = [[] for _ in range(args.num_procs)]
    reader_threads: List[threading.Thread] = []

    print(
        f"Launching {args.num_procs} processes, role={args.role}, max_requests_per_proc={args.max_requests}, "
        f"total_workers={args.num_workers}, "
        f"prefix={run_prefix}",
        flush=True,
    )
    print(f"Per-process workers: {per_proc_workers}", flush=True)

    for i in range(args.num_procs):
        proc_idx = i + 1
        proc_prefix = f"{run_prefix}p{proc_idx}_"
        cmd = [
            args.python_bin,
            str(script_path),
            "--role",
            args.role,
            "--max-requests",
            str(args.max_requests),
            "--num-workers",
            str(per_proc_workers[i]),
            "--key-prefix",
            proc_prefix,
            *child_args,
        ]
        print(f"[P{proc_idx}] CMD: {' '.join(cmd)}", flush=True)
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=os.environ.copy(),
        )
        processes.append(process)

        t = threading.Thread(
            target=stream_process_output,
            args=(proc_idx, process, output_lines[i]),
            daemon=True,
        )
        t.start()
        reader_threads.append(t)

    results: List[ProcResult] = []
    for i, process in enumerate(processes):
        exit_code = process.wait()
        reader_threads[i].join(timeout=5)
        combined = "\n".join(output_lines[i])
        wall_tp = parse_last_float(r"Throughput \(wall time\):\s+([0-9.]+)\s+MB/s", combined)
        total_ops = parse_last_int(r"Total operations:\s+([0-9]+)", combined)
        results.append(
            ProcResult(
                proc_idx=i + 1,
                exit_code=exit_code,
                output=combined,
                wall_throughput_mbps=wall_tp,
                total_operations=total_ops,
            )
        )

    print("\n=== Parallel Run Summary ===", flush=True)
    sum_wall_tp = 0.0
    for res in results:
        tp = res.wall_throughput_mbps if res.wall_throughput_mbps is not None else 0.0
        sum_wall_tp += tp
        print(
            f"P{res.proc_idx}: exit={res.exit_code}, total_ops={res.total_operations}, "
            f"wall_throughput={tp:.2f} MB/s",
            flush=True,
        )
    print(f"SUM wall throughput: {sum_wall_tp:.2f} MB/s ({sum_wall_tp / 1024:.2f} GB/s)", flush=True)

    failed = [res.proc_idx for res in results if res.exit_code != 0]
    if failed:
        print(f"Failed processes: {failed}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

