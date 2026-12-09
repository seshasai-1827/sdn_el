#!/usr/bin/env python3
"""Save parsed SDN slicing metrics and generate separate clean evaluation plots."""

import argparse
import csv
import json
import re
from pathlib import Path

from collect_stats import parse_iperf, parse_ping

PATH_PORTS = {
    "A": "s1-eth4",
    "B": "s1-eth5",
}


def parse_iperf_intervals(path: Path):
    """Extract per-second throughput (Mbps) and jitter (ms) from an iperf3 log."""
    intervals = []
    if not path or not path.exists() or path.stat().st_size == 0:
        return intervals

    line_re = re.compile(
        r"\[\s*\d+\]\s+([0-9.]+)-([0-9.]+)\s+sec\s+[0-9.]+\s+[KMG]?Bytes\s+([0-9.]+)\s+([KMG]?bits/sec)(?:\s+([0-9.]+)\s*ms)?"
    )
    for line in path.read_text(errors="ignore").splitlines():
        if "sender" in line or "receiver" in line or "Interval" in line:
            continue
        m = line_re.search(line)
        if m:
            end_s = float(m.group(2))
            val = float(m.group(3))
            unit = m.group(4)
            if unit.startswith("K"):
                mbps = val / 1000.0
            elif unit.startswith("G"):
                mbps = val * 1000.0
            else:
                mbps = val
            jitter = float(m.group(5)) if m.group(5) is not None else None
            intervals.append({"t_end": end_s, "mbps": mbps, "jitter_ms": jitter})
    return intervals


def _to_mbps(bitrate_str: str):
    if not bitrate_str or bitrate_str == "N/A":
        return 0.0
    m = re.match(r"([0-9.]+)\s*([KMG]?)bits/sec", bitrate_str.strip())
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2)
    if unit == "K":
        return val / 1000.0
    if unit == "G":
        return val * 1000.0
    return val


def _to_float_or_none(val):
    if val is None or val == "N/A":
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def build_summary_record(mode: str, log_dir: Path, prefix: str = "", observed_path: str = "B"):
    p = prefix if prefix else f"{mode}_"
    ping_data = parse_ping(log_dir / f"{p}ping_critical.txt") or {}
    crit_data = parse_iperf(log_dir / f"{p}iperf_critical.txt") or {}
    vid_data = parse_iperf(log_dir / f"{p}iperf_video.txt") or {}
    iot_data = parse_iperf(log_dir / f"{p}iperf_iot.txt") or {}

    return {
        "mode": mode,
        "observed_path": observed_path,
        "observed_port": PATH_PORTS.get(observed_path, "s1-eth5"),
        "critical_bitrate": crit_data.get("bitrate", "N/A"),
        "critical_mbps": _to_mbps(crit_data.get("bitrate", "")),
        "video_bitrate": vid_data.get("bitrate", "N/A"),
        "video_mbps": _to_mbps(vid_data.get("bitrate", "")),
        "video_jitter_ms": vid_data.get("jitter_ms", "N/A"),
        "video_udp_loss_pct": vid_data.get("udp_loss_pct", "N/A"),
        "iot_bitrate": iot_data.get("bitrate", "N/A"),
        "iot_mbps": _to_mbps(iot_data.get("bitrate", "")),
        "ping_loss_pct": ping_data.get("loss_pct", "N/A"),
        "rtt_min_ms": ping_data.get("rtt_min_ms", "N/A"),
        "rtt_avg_ms": ping_data.get("rtt_avg_ms", "N/A"),
        "rtt_max_ms": ping_data.get("rtt_max_ms", "N/A"),
        "intervals": {
            "critical": parse_iperf_intervals(log_dir / f"{p}iperf_critical.txt"),
            "video": parse_iperf_intervals(log_dir / f"{p}iperf_video.txt"),
            "iot": parse_iperf_intervals(log_dir / f"{p}iperf_iot.txt"),
        },
    }


def save_data(record: dict, out_file: Path):
    out_file.parent.mkdir(parents=True, exist_ok=True)
    suffix = out_file.suffix.lower()
    if suffix == ".csv":
        flat = {k: v for k, v in record.items() if k != "intervals"}
        write_header = not out_file.exists() or out_file.stat().st_size == 0
        with out_file.open("a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(flat.keys()))
            if write_header:
                writer.writeheader()
            writer.writerow(flat)
    else:
        out_file.write_text(json.dumps(record, indent=2))


def _path_tag(record: dict) -> str:
    path_id = record.get("observed_path", "B")
    port = record.get("observed_port", PATH_PORTS.get(path_id, "s1-eth5"))
    return f"{record['mode']}, Path {path_id} / {port}"


def _plot_throughput(record: dict, out_path: Path, plt):
    fig, ax = plt.subplots(figsize=(8, 4.5))
    has_data = False
    for slice_name, label in [
        ("critical", "Critical (h1->h4)"),
        ("video", "Video (h2->h5)"),
        ("iot", "IoT (h3->h6)"),
    ]:
        pts = record.get("intervals", {}).get(slice_name, [])
        if pts:
            ax.plot([p["t_end"] for p in pts], [p["mbps"] for p in pts], marker="o", label=label)
            has_data = True

    ax.set_title(f"Slice Throughput Over Time ({_path_tag(record)})")
    ax.set_xlabel("Time (s)")
    ax.set_ylabel("Throughput (Mbps)")
    ax.grid(True, alpha=0.3)
    if has_data:
        ax.legend()
    else:
        ax.text(0.5, 0.5, "No interval throughput data", ha="center", va="center", transform=ax.transAxes)
    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close(fig)


def _plot_jitter(record: dict, out_path: Path, plt):
    fig, ax = plt.subplots(figsize=(8, 4.5))
    vid_pts = [p for p in record.get("intervals", {}).get("video", []) if p.get("jitter_ms") is not None]
    if vid_pts:
        ax.plot(
            [p["t_end"] for p in vid_pts],
            [p["jitter_ms"] for p in vid_pts],
            marker="^",
            color="tab:purple",
            label="Video UDP Jitter (ms)",
        )
        ax.set_xlabel("Time (s)")
        ax.legend()
    else:
        jit_val = _to_float_or_none(record.get("video_jitter_ms")) or 0.0
        ax.bar(["Video Jitter"], [jit_val], color="tab:purple", width=0.4)

    ax.set_title(f"Video Slice Jitter ({_path_tag(record)})")
    ax.set_ylabel("Jitter (ms)")
    ax.grid(True, alpha=0.3)
    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close(fig)


def _plot_packet_loss(record: dict, out_path: Path, plt):
    fig, ax = plt.subplots(figsize=(7, 4.5))
    ping_loss = _to_float_or_none(record.get("ping_loss_pct")) or 0.0
    udp_loss = _to_float_or_none(record.get("video_udp_loss_pct")) or 0.0

    labels = ["Critical Ping Loss (%)", "Video UDP Loss (%)"]
    values = [ping_loss, udp_loss]
    bars = ax.bar(labels, values, color=["tab:blue", "tab:orange"], width=0.45)
    for bar, v in zip(bars, values):
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height(),
            f"{v:.1f}%",
            ha="center",
            va="bottom",
            fontsize=10,
        )

    ax.set_title(f"Packet Loss ({_path_tag(record)})")
    ax.set_ylabel("Packet Loss (%)")
    ax.set_ylim(0, max(105.0, max(values) * 1.2))
    ax.grid(True, axis="y", alpha=0.3)
    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close(fig)


def _plot_latency(record: dict, out_path: Path, plt):
    fig, ax = plt.subplots(figsize=(7, 4.5))
    rtt_min = _to_float_or_none(record.get("rtt_min_ms")) or 0.0
    rtt_avg = _to_float_or_none(record.get("rtt_avg_ms")) or 0.0
    rtt_max = _to_float_or_none(record.get("rtt_max_ms")) or 0.0

    labels = ["RTT Min (ms)", "RTT Avg (ms)", "RTT Max (ms)"]
    values = [rtt_min, rtt_avg, rtt_max]
    bars = ax.bar(labels, values, color=["tab:green", "tab:cyan", "tab:red"], width=0.45)
    for bar, v in zip(bars, values):
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height(),
            f"{v:.1f} ms",
            ha="center",
            va="bottom",
            fontsize=9,
        )

    ax.set_title(f"Critical Slice RTT Latency ({_path_tag(record)})")
    ax.set_ylabel("Latency (ms)")
    ax.set_ylim(0, max(10.0, max(values) * 1.2))
    ax.grid(True, axis="y", alpha=0.3)
    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close(fig)


def generate_plots(record: dict, plot_prefix_or_file: Path):
    try:
        import matplotlib.pyplot as plt
    except ImportError:
        print("[!] matplotlib is not installed; skipping plot generation (pip install matplotlib).")
        return []

    plot_prefix_or_file.parent.mkdir(parents=True, exist_ok=True)
    stem = plot_prefix_or_file.stem
    if stem.endswith("_plot"):
        stem = stem[: -len("_plot")]
    base = plot_prefix_or_file.parent / stem

    tp_file = Path(f"{base}_throughput.png")
    jit_file = Path(f"{base}_jitter.png")
    loss_file = Path(f"{base}_packet_loss.png")
    lat_file = Path(f"{base}_latency.png")

    _plot_throughput(record, tp_file, plt)
    _plot_jitter(record, jit_file, plt)
    _plot_packet_loss(record, loss_file, plt)
    _plot_latency(record, lat_file, plt)
    return [tp_file, jit_file, loss_file, lat_file]


def main():
    parser = argparse.ArgumentParser(description="Save slicing stats and generate individual plots")
    parser.add_argument("--mode", required=True, choices=["baseline", "static", "dynamic"])
    parser.add_argument("--path", default="B", choices=["A", "B"], help="Observed path label (default: B)")
    parser.add_argument("--log-dir", default="/tmp", help="Directory containing ping/iperf logs")
    parser.add_argument("--prefix", default="", help="Log file prefix (defaults to '<mode>_')")
    parser.add_argument("--save-data", default="", help="Output file path (default: <mode>_results.json)")
    parser.add_argument("--plot-out", default="", help="Output plot base path/name (default: <mode>_plot.png)")
    args = parser.parse_args()

    save_path = Path(args.save_data) if args.save_data else Path(f"{args.mode}_results.json")
    plot_base = Path(args.plot_out) if args.plot_out else Path(f"{args.mode}_plot.png")

    record = build_summary_record(
        mode=args.mode,
        log_dir=Path(args.log_dir),
        prefix=args.prefix,
        observed_path=args.path,
    )

    save_data(record, save_path)
    print(f"Saved metrics data to: {save_path}")

    created = generate_plots(record, plot_base)
    for f in created:
        print(f"Saved plot to: {f}")


if __name__ == "__main__":
    main()