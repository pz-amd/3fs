#!/usr/bin/env bash

set -euo pipefail

INTERVAL_SEC=1
DEVICE=""
PORT=1
RUN_ONCE=0
WORD_BYTES=4
SOURCE_MODE="auto"
NETDEV=""

usage() {
  cat <<'EOF'
Usage: monitor_rdma_traffic.sh [options]

Monitor RDMA traffic using:
  - InfiniBand/RDMA counters: /sys/class/infiniband/<dev>/ports/<port>/counters
  - Netdev counters fallback: /sys/class/net/<if>/statistics

Options:
  -d, --device <name>     RDMA device (default: first device found)
  -p, --port <num>        Port number on the RDMA device (default: 1)
  -i, --interval <sec>    Sampling interval in seconds (default: 1)
  -1, --once              Print one sample and exit
      --source <mode>     Counter source: auto|ib|netdev (default: auto)
      --netdev <name>     Netdev for netdev mode (default: inferred from RDMA dev)
      --word-bytes <num>  Bytes per counter word for *_data counters (default: 4)
  -h, --help              Show this help

Examples:
  ./monitor_rdma_traffic.sh
  ./monitor_rdma_traffic.sh -d mlx5_0 -p 1 -i 0.5
  ./monitor_rdma_traffic.sh --source netdev --netdev ens2f0np0
  ./monitor_rdma_traffic.sh --once
EOF
}

die() {
  echo "ERROR: $*" >&2
  exit 1
}

read_counter() {
  local path="$1"
  local value
  [[ -r "$path" ]] || return 1
  value="$(cat "$path" 2>/dev/null)" || return 1
  value="${value//[[:space:]]/}"
  [[ -n "$value" ]] || value=0
  printf "%s" "$value"
}

human_bytes() {
  local value="$1"
  awk -v bytes="$value" '
    BEGIN {
      split("B KiB MiB GiB TiB PiB", u, " ");
      i = 1;
      while (bytes >= 1024 && i < 6) {
        bytes /= 1024;
        i++;
      }
      printf("%.2f %s", bytes, u[i]);
    }'
}

calc_bps_from_words() {
  local delta_words="$1"
  local elapsed_ns="$2"
  awk -v dw="$delta_words" -v ns="$elapsed_ns" -v wb="$WORD_BYTES" '
    BEGIN {
      if (ns <= 0) {
        print 0;
        exit;
      }
      # Counters report words for *_data; convert to bytes.
      print (dw * wb * 1000000000.0) / ns;
    }'
}

calc_bps_from_bytes() {
  local delta_bytes="$1"
  local elapsed_ns="$2"
  awk -v db="$delta_bytes" -v ns="$elapsed_ns" '
    BEGIN {
      if (ns <= 0) {
        print 0;
        exit;
      }
      print (db * 1000000000.0) / ns;
    }'
}

calc_pps() {
  local delta_pkts="$1"
  local elapsed_ns="$2"
  awk -v p="$delta_pkts" -v ns="$elapsed_ns" '
    BEGIN {
      if (ns <= 0) print "0";
      else printf("%.0f", p * 1000000000.0 / ns);
    }'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -d|--device)
      DEVICE="${2:-}"
      shift 2
      ;;
    -p|--port)
      PORT="${2:-}"
      shift 2
      ;;
    -i|--interval)
      INTERVAL_SEC="${2:-}"
      shift 2
      ;;
    -1|--once)
      RUN_ONCE=1
      shift
      ;;
    --word-bytes)
      WORD_BYTES="${2:-}"
      shift 2
      ;;
    --source)
      SOURCE_MODE="${2:-}"
      shift 2
      ;;
    --netdev)
      NETDEV="${2:-}"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "Unknown argument: $1 (use --help)"
      ;;
  esac
done

[[ "$INTERVAL_SEC" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "Interval must be numeric"
[[ "$PORT" =~ ^[0-9]+$ ]] || die "Port must be an integer"
[[ "$WORD_BYTES" =~ ^[0-9]+$ ]] || die "--word-bytes must be a positive integer"
[[ "$SOURCE_MODE" =~ ^(auto|ib|netdev)$ ]] || die "--source must be one of: auto, ib, netdev"
(( WORD_BYTES > 0 )) || die "--word-bytes must be > 0"

if [[ -z "$DEVICE" ]]; then
  first_device="$(ls /sys/class/infiniband 2>/dev/null | head -n 1 || true)"
  [[ -n "$first_device" ]] || die "No RDMA device found under /sys/class/infiniband"
  DEVICE="$first_device"
fi

BASE="/sys/class/infiniband/$DEVICE/ports/$PORT/counters"
[[ -d "$BASE" ]] || die "Counters directory not found: $BASE"

PORT_STATE="$(cat "/sys/class/infiniband/$DEVICE/ports/$PORT/state" 2>/dev/null || true)"
LINK_LAYER="$(cat "/sys/class/infiniband/$DEVICE/ports/$PORT/link_layer" 2>/dev/null || true)"

if [[ -z "$NETDEV" ]]; then
  NETDEV="$(ls "/sys/class/infiniband/$DEVICE/device/net" 2>/dev/null | head -n 1 || true)"
fi

IB_RX_DATA_FILE="$BASE/port_rcv_data"
IB_TX_DATA_FILE="$BASE/port_xmit_data"
IB_RX_PKTS_FILE="$BASE/port_rcv_packets"
IB_TX_PKTS_FILE="$BASE/port_xmit_packets"

ND_RX_DATA_FILE="/sys/class/net/$NETDEV/statistics/rx_bytes"
ND_TX_DATA_FILE="/sys/class/net/$NETDEV/statistics/tx_bytes"
ND_RX_PKTS_FILE="/sys/class/net/$NETDEV/statistics/rx_packets"
ND_TX_PKTS_FILE="/sys/class/net/$NETDEV/statistics/tx_packets"

can_use_ib() {
  local a b c d
  a="$(read_counter "$IB_RX_DATA_FILE")" || return 1
  b="$(read_counter "$IB_TX_DATA_FILE")" || return 1
  c="$(read_counter "$IB_RX_PKTS_FILE")" || return 1
  d="$(read_counter "$IB_TX_PKTS_FILE")" || return 1
  return 0
}

can_use_netdev() {
  [[ -n "$NETDEV" ]] || return 1
  local a b c d
  a="$(read_counter "$ND_RX_DATA_FILE")" || return 1
  b="$(read_counter "$ND_TX_DATA_FILE")" || return 1
  c="$(read_counter "$ND_RX_PKTS_FILE")" || return 1
  d="$(read_counter "$ND_TX_PKTS_FILE")" || return 1
  return 0
}

COUNTER_SOURCE="$SOURCE_MODE"
if [[ "$SOURCE_MODE" == "auto" ]]; then
  if can_use_ib; then
    COUNTER_SOURCE="ib"
  elif can_use_netdev; then
    COUNTER_SOURCE="netdev"
    echo "INFO: Falling back to netdev counters for $NETDEV (IB counters unavailable)."
  else
    die "Cannot read IB or netdev counters for device=$DEVICE port=$PORT"
  fi
elif [[ "$SOURCE_MODE" == "ib" ]]; then
  can_use_ib || die "IB counters unreadable for device=$DEVICE port=$PORT (state='${PORT_STATE:-unknown}', link_layer='${LINK_LAYER:-unknown}')"
else
  can_use_netdev || die "Netdev counters unreadable for netdev='${NETDEV:-<none>}'"
fi

if [[ "$COUNTER_SOURCE" == "ib" ]]; then
  RX_DATA_FILE="$IB_RX_DATA_FILE"
  TX_DATA_FILE="$IB_TX_DATA_FILE"
  RX_PKTS_FILE="$IB_RX_PKTS_FILE"
  TX_PKTS_FILE="$IB_TX_PKTS_FILE"
else
  RX_DATA_FILE="$ND_RX_DATA_FILE"
  TX_DATA_FILE="$ND_TX_DATA_FILE"
  RX_PKTS_FILE="$ND_RX_PKTS_FILE"
  TX_PKTS_FILE="$ND_TX_PKTS_FILE"
fi

echo "Monitoring RDMA traffic on device=$DEVICE port=$PORT interval=${INTERVAL_SEC}s source=$COUNTER_SOURCE"
if [[ "$COUNTER_SOURCE" == "netdev" ]]; then
  echo "Using netdev=$NETDEV (port_state='${PORT_STATE:-unknown}', link_layer='${LINK_LAYER:-unknown}')"
fi
echo "Press Ctrl-C to stop."
printf "%-19s  %14s  %14s  %12s  %12s\n" \
  "timestamp" "rx_rate" "tx_rate" "rx_pps" "tx_pps"

prev_ts="$(date +%s%N)"
prev_rx_data="$(read_counter "$RX_DATA_FILE")" || die "Failed to read counter: $RX_DATA_FILE"
prev_tx_data="$(read_counter "$TX_DATA_FILE")" || die "Failed to read counter: $TX_DATA_FILE"
prev_rx_pkts="$(read_counter "$RX_PKTS_FILE")" || die "Failed to read counter: $RX_PKTS_FILE"
prev_tx_pkts="$(read_counter "$TX_PKTS_FILE")" || die "Failed to read counter: $TX_PKTS_FILE"

while true; do
  sleep "$INTERVAL_SEC"

  now_ts="$(date +%s%N)"
  now_rx_data="$(read_counter "$RX_DATA_FILE")" || die "Failed to read counter: $RX_DATA_FILE"
  now_tx_data="$(read_counter "$TX_DATA_FILE")" || die "Failed to read counter: $TX_DATA_FILE"
  now_rx_pkts="$(read_counter "$RX_PKTS_FILE")" || die "Failed to read counter: $RX_PKTS_FILE"
  now_tx_pkts="$(read_counter "$TX_PKTS_FILE")" || die "Failed to read counter: $TX_PKTS_FILE"

  elapsed_ns=$((now_ts - prev_ts))
  d_rx_data=$((now_rx_data - prev_rx_data))
  d_tx_data=$((now_tx_data - prev_tx_data))
  d_rx_pkts=$((now_rx_pkts - prev_rx_pkts))
  d_tx_pkts=$((now_tx_pkts - prev_tx_pkts))

  if [[ "$COUNTER_SOURCE" == "ib" ]]; then
    rx_bps="$(calc_bps_from_words "$d_rx_data" "$elapsed_ns")"
    tx_bps="$(calc_bps_from_words "$d_tx_data" "$elapsed_ns")"
  else
    rx_bps="$(calc_bps_from_bytes "$d_rx_data" "$elapsed_ns")"
    tx_bps="$(calc_bps_from_bytes "$d_tx_data" "$elapsed_ns")"
  fi

  rx_rate="$(human_bytes "$rx_bps")/s"
  tx_rate="$(human_bytes "$tx_bps")/s"
  rx_pps="$(calc_pps "$d_rx_pkts" "$elapsed_ns")"
  tx_pps="$(calc_pps "$d_tx_pkts" "$elapsed_ns")"

  printf "%-19s  %14s  %14s  %12s  %12s\n" \
    "$(date '+%Y-%m-%d %H:%M:%S')" "$rx_rate" "$tx_rate" "$rx_pps" "$tx_pps"

  prev_ts="$now_ts"
  prev_rx_data="$now_rx_data"
  prev_tx_data="$now_tx_data"
  prev_rx_pkts="$now_rx_pkts"
  prev_tx_pkts="$now_tx_pkts"

  if [[ "$RUN_ONCE" -eq 1 ]]; then
    break
  fi
done
