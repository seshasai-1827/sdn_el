#!/usr/bin/env python3
"""Parse ping and iperf3 logs for Critical, Video, and IoT slices."""

import argparse
import re
from pathlib import Path


def parse_ping(path: Path):
    if not path.exists() or path.stat().st_size == 0:
        return None
    text = path.read_text(errors="ignore")
    loss_match = re.search(r"(\d+(?:\.\d+)?)% packet loss", text)
    rtt_match = re.search(
        r"rtt min/avg/max/mdev = ([0-9.]+)/([0-9.]+)/([0-9.]+)/([0-9.]+)",
        text,
    )
    return {
        "loss_pct": loss_match.group(1) if loss_match else "N/A",
        "rtt_min_ms": rtt_match.group(1) if rtt_match else "N/A",
        "rtt_avg_ms": rtt_match.group(2) if rtt_match else "N/A",
        "rtt_max_ms": rtt_match.group(3) if rtt_match else "N/A",
    }


def parse_iperf(path: Path):
    if not path.exists() or path.stat().st_size == 0:
        return None
    text = path.read_text(errors="ignore")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    summary_lines = [l for l in lines if "sec" in l and "bits/sec" in l]
    if not summary_lines:
        return {
            "bitrate": "N/A",
            "jitter_ms": "N/A",
            "udp_loss_pct": "N/A",
            "raw": lines[-1] if lines else "",
        }

    last_line = summary_lines[-1]
    if "0.00 Bytes" in last_line and len(summary_lines) >= 2:
        last_line = summary_lines[-2]

    bitrate_match = re.findall(r"([0-9.]+\s*[KMG]?bits/sec)", last_line)
    jitter_match = re.search(r"([0-9.]+)\s*ms", last_line)
    udp_loss_match = re.search(r"(\d+)/(\d+)\s*\(([0-9.]+)%\)", last_line)

    return {
        "bitrate": bitrate_match[-1] if bitrate_match else "N/A",
        "jitter_ms": jitter_match.group(1) if jitter_match else "N/A",
        "udp_loss_pct": udp_loss_match.group(3) if udp_loss_match else "N/A",
        "raw": last_line,
    }


def main():
    parser = argparse.ArgumentParser(description="Summarize SDN slicing test logs")
    parser.add_argument("--prefix", default="", help="Optional prefix like baseline_, static_, dynamic_")
    parser.add_argument("--dir", default="/tmp", help="Directory containing log files")
    args = parser.parse_args()

    log_dir = Path(args.dir)
    p = args.prefix

    ping_info = parse_ping(log_dir / f"{p}ping_critical.txt")
    crit_info = parse_iperf(log_dir / f"{p}iperf_critical.txt")
    vid_info = parse_iperf(log_dir / f"{p}iperf_video.txt")
    iot_info = parse_iperf(log_dir / f"{p}iperf_iot.txt")

    print(f"=== Stats Summary (prefix='{p or 'none'}') ===")
    print(f"Critical Ping : {ping_info if ping_info else 'No data / empty log'}")
    print(f"Critical iperf: {crit_info if crit_info else 'No data / empty log'}")
    print(f"Video iperf   : {vid_info if vid_info else 'No data / empty log'}")
    print(f"IoT iperf     : {iot_info if iot_info else 'No data / empty log'}")


if __name__ == "__main__":
    main()