#!/usr/bin/env python3

import argparse
import datetime as dt
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import List


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Capture node-local iostat output on a storage node."
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=1,
        help="Sampling interval in seconds (default: 1)",
    )
    parser.add_argument(
        "--duration",
        type=int,
        default=60,
        help="Capture duration in seconds (default: 60)",
    )
    parser.add_argument(
        "--devices",
        nargs="*",
        default=[],
        help="Optional device list (e.g. nvme0n1 nvme1n1). Empty means all devices.",
    )
    parser.add_argument(
        "--output",
        default="",
        help="Optional output file path. Default: ./iostat_<host>_<timestamp>.log",
    )
    parser.add_argument(
        "--human",
        action="store_true",
        help="Use MB/s units (iostat -m). Default is KB/s.",
    )
    return parser.parse_args()


def build_output_path(output_arg: str) -> Path:
    if output_arg:
        return Path(output_arg).expanduser().resolve()
    host = socket.gethostname()
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    return Path.cwd() / f"iostat_{host}_{stamp}.log"


def main() -> int:
    args = parse_args()
    if args.interval <= 0 or args.duration <= 0:
        print("Both --interval and --duration must be > 0.", file=sys.stderr)
        return 2

    iostat_bin = shutil.which("iostat")
    if not iostat_bin:
        print("Cannot find `iostat`. Please install sysstat package.", file=sys.stderr)
        return 127

    sample_count = max(2, args.duration // args.interval + 1)
    output_path = build_output_path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # -d: device report, -x: extended stats, -t: timestamp per sample
    cmd: List[str] = [iostat_bin, "-d", "-x", "-t"]
    if args.human:
        cmd.append("-m")
    cmd += [str(args.interval), str(sample_count)]
    cmd += args.devices

    header = [
        f"# host: {socket.gethostname()}",
        f"# start_time: {dt.datetime.now().isoformat()}",
        f"# interval_sec: {args.interval}",
        f"# duration_sec: {args.duration}",
        f"# sample_count: {sample_count}",
        f"# command: {' '.join(cmd)}",
        "",
    ]

    print(f"Writing iostat output to: {output_path}")
    with output_path.open("w", encoding="utf-8") as f:
        f.write("\n".join(header))
        f.flush()
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        assert proc.stdout is not None
        for line in proc.stdout:
            print(line, end="")
            f.write(line)
        rc = proc.wait()

    if rc != 0:
        print(f"iostat exited with code {rc}", file=sys.stderr)
        return rc

    print(f"\nDone. Saved: {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
