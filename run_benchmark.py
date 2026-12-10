#!/usr/bin/env python3
"""Automated single-run traffic & stats runner for SDN network slicing."""

import argparse
import subprocess
import sys
import time
from pathlib import Path

from collect_stats import parse_iperf, parse_ping

PATH_PORTS = {
    "A": "s1-eth4",
    "B": "s1-eth5",
}


def run_cmd(cmd, check: bool = True):
    use_shell = isinstance(cmd, str)
    res = subprocess.run(cmd, shell=use_shell, text=True, capture_output=True)
    if check and res.returncode != 0:
        err_cmd = cmd if use_shell else " ".join(cmd)
        raise RuntimeError(f"Command failed ({res.returncode}): {err_cmd}\n{res.stderr.strip()}")
    return res


def setup_qos_queues(port: str = "s1-eth4"):
    run_cmd(["ovs-vsctl", "--if-exists", "clear", "Port", port, "qos"], check=False)
    cmd = [
        "ovs-vsctl",
        "--", "--id=@q1", "create", "Queue", "other-config:min-rate=3000000:max-rate=10000000",
        "--", "--id=@q2", "create", "Queue", "other-config:min-rate=4000000:max-rate=8000000",
        "--", "--id=@q3", "create", "Queue", "other-config:min-rate=1000000:max-rate=3000000",
        "--", "--id=@qos", "create", "QoS", "type=linux-htb", "other-config:max-rate=10000000",
        "queues:1=@q1", "queues:2=@q2", "queues:3=@q3",
        "--", "set", "Port", port, "qos=@qos",
    ]
    run_cmd(cmd, check=True)


def main():
    parser = argparse.ArgumentParser(description="Run slice traffic & collect stats automatically")
    parser.add_argument("--mode", required=True, choices=["baseline", "static", "dynamic"])
    parser.add_argument("--path", default="A", choices=["A", "B"], help="Path to observe (default: A)")
    parser.add_argument("--ctrl-ip", default="127.0.0.1")
    parser.add_argument("--ctrl-port", type=int, default=6633)
    parser.add_argument("--bw-a", type=float, default=10.0)
    parser.add_argument("--bw-b", type=float, default=20.0)
    parser.add_argument("--duration", type=int, default=8)
    parser.add_argument("--out-dir", default="/tmp")
    parser.add_argument("--save-data", default="", help="Optional output data path (default: <mode>_results.json)")
    parser.add_argument("--plot-out", default="", help="Optional output plot base path (default: <mode>_plot.png)")
    args = parser.parse_args()

    observed_port = PATH_PORTS[args.path]
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"{args.mode}_"

    ping_log = out_dir / f"{prefix}ping_critical.txt"
    crit_log = out_dir / f"{prefix}iperf_critical.txt"
    vid_log = out_dir / f"{prefix}iperf_video.txt"
    iot_log = out_dir / f"{prefix}iperf_iot.txt"

    run_cmd("mn -c", check=False)

    mn_script = out_dir / f"{prefix}mn_cmds.txt"
    mn_script.write_text(
        f"h4 iperf3 -s -p 5201 -D\n"
        f"h5 iperf3 -s -p 5202 -D\n"
        f"h6 iperf3 -s -p 5203 -D\n"
        f"sh sleep 0.5\n"
        f"h1 ping -c 10 -i 0.5 10.0.1.4 > {ping_log} 2>&1 &\n"
        f"h1 iperf3 -c 10.0.1.4 -p 5201 -t {args.duration} > {crit_log} 2>&1 &\n"
        f"h2 iperf3 -c 10.0.1.5 -p 5202 -u -b 9M -t {args.duration} > {vid_log} 2>&1 &\n"
        f"h3 iperf3 -c 10.0.1.6 -p 5203 -t {args.duration} > {iot_log} 2>&1 &\n"
        f"sh sleep {args.duration + 3}\n"
        f"h4 pkill -f iperf3\n"
        f"h5 pkill -f iperf3\n"
        f"h6 pkill -f iperf3\n"
        f"exit\n"
    )

    mn_proc = subprocess.Popen(
        [
            "python3",
            "/home/storm1827/sdn-slicing/topo_slicing.py",
            "--ctrl-ip",
            args.ctrl_ip,
            "--ctrl-port",
            str(args.ctrl_port),
            "--bw-a",
            str(args.bw_a),
            "--bw-b",
            str(args.bw_b),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    time.sleep(2.0)
    # Attach HTB queues to bottleneck s1-eth4 so Queue 1 protects Critical traffic
    if args.mode != "baseline":
        setup_qos_queues("s1-eth4")

    mn_proc.communicate(input=mn_script.read_text())

    deadline = time.time() + 10
    while time.time() < deadline:
        check = run_cmd("pgrep -f 'iperf3 -c' || true", check=False)
        if not check.stdout.strip():
            break
        time.sleep(0.5)

    print(f"\n=== Results for mode='{args.mode}' (Observed Path {args.path}: {observed_port}) ===")
    print("Critical Ping :", parse_ping(ping_log) or "No data / empty log")
    print("Critical iperf:", parse_iperf(crit_log) or "No data / empty log")
    print("Video iperf   :", parse_iperf(vid_log) or "No data / empty log")
    print("IoT iperf     :", parse_iperf(iot_log) or "No data / empty log")

    for label, path in [("critical", crit_log), ("video", vid_log), ("iot", iot_log)]:
        if path.exists() and path.stat().st_size > 0:
            txt = path.read_text(errors="ignore").strip()
            if "error" in txt.lower() or "refused" in txt.lower() or "not found" in txt.lower():
                print(f"[!] iperf3 {label} message: {txt.splitlines()[-1]}")

    save_path = args.save_data or f"{args.mode}_results.json"
    plot_path = args.plot_out or f"{args.mode}_plot.png"

    venv_python = Path("/home/storm1827/ryu-venv/bin/python")
    py_exec = str(venv_python) if venv_python.exists() else sys.executable

    plot_cmd = [
        py_exec,
        "/home/storm1827/sdn-slicing/plot_stats.py",
        "--mode",
        args.mode,
        "--path",
        args.path,
        "--log-dir",
        str(out_dir),
        "--prefix",
        prefix,
        "--save-data",
        save_path,
        "--plot-out",
        plot_path,
    ]
    run_cmd(plot_cmd, check=True)

    run_cmd("mn -c", check=False)


if __name__ == "__main__":
    main()