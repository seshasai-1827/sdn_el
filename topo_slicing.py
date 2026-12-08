#!/usr/bin/env python3
"""
Multi-switch, multi-path Mininet topology for SDN-based dynamic QoS-aware
network slicing (Video, IoT, Critical).

Topology:
  [h1: Critical] --\
  [h2: Video]    ---+-- (s1) --[Path A: s2]--+-- (s4) -- [h4: Critical Rx]
  [h3: IoT]      --/        \--[Path B: s3]--/        |-- [h5: Video Rx]
                                                       \-- [h6: IoT Rx]
"""

import argparse
from mininet.cli import CLI
from mininet.link import TCLink
from mininet.log import info, setLogLevel
from mininet.net import Mininet
from mininet.node import OVSKernelSwitch, RemoteController
from mininet.topo import Topo


class SlicingDiamondTopo(Topo):
    def build(self, bw_path_a=10, bw_path_b=20, bw_access=100):
        # Switches: s1 = ingress, s2 = Path A, s3 = Path B, s4 = egress
        s1 = self.addSwitch("s1", protocols="OpenFlow13")
        s2 = self.addSwitch("s2", protocols="OpenFlow13")
        s3 = self.addSwitch("s3", protocols="OpenFlow13")
        s4 = self.addSwitch("s4", protocols="OpenFlow13")

        # Sender hosts on ingress switch s1
        h1 = self.addHost("h1", ip="10.0.1.1/24", mac="00:00:00:00:01:01")  # Critical
        h2 = self.addHost("h2", ip="10.0.1.2/24", mac="00:00:00:00:01:02")  # Video
        h3 = self.addHost("h3", ip="10.0.1.3/24", mac="00:00:00:00:01:03")  # IoT

        # Receiver hosts on egress switch s4
        h4 = self.addHost("h4", ip="10.0.1.4/24", mac="00:00:00:00:01:04")  # Critical Rx
        h5 = self.addHost("h5", ip="10.0.1.5/24", mac="00:00:00:00:01:05")  # Video Rx
        h6 = self.addHost("h6", ip="10.0.1.6/24", mac="00:00:00:00:01:06")  # IoT Rx

        # Access links (s1 <-> senders)
        self.addLink(h1, s1, bw=bw_access, delay="1ms")
        self.addLink(h2, s1, bw=bw_access, delay="1ms")
        self.addLink(h3, s1, bw=bw_access, delay="1ms")

        # Access links (s4 <-> receivers)
        self.addLink(s4, h4, bw=bw_access, delay="1ms")
        self.addLink(s4, h5, bw=bw_access, delay="1ms")
        self.addLink(s4, h6, bw=bw_access, delay="1ms")

        # Path A via s2 (lower latency, tighter bandwidth to trigger congestion)
        self.addLink(s1, s2, bw=bw_path_a, delay="2ms")
        self.addLink(s2, s4, bw=bw_path_a, delay="2ms")

        # Path B via s3 (higher bandwidth alternative path)
        self.addLink(s1, s3, bw=bw_path_b, delay="5ms")
        self.addLink(s3, s4, bw=bw_path_b, delay="5ms")


def print_port_map(net):
    info("\n*** Switch Port Mapping ***\n")
    for sw in net.switches:
        ports = []
        for intf in sw.intfList():
            if intf.name == "lo":
                continue
            peer = intf.link.intf1 if intf.link and intf.link.intf2 == intf else (
                intf.link.intf2 if intf.link else None
            )
            peer_name = peer.node.name if peer else "?"
            ports.append(f"port {sw.ports[intf]}:{intf.name} <-> {peer_name}")
        info(f"  {sw.name} (dpid={int(sw.dpid, 16)}): " + ", ".join(ports) + "\n")
    info("\n")


def run(ctrl_ip="127.0.0.1", ctrl_port=6633, bw_a=10, bw_b=20):
    topo = SlicingDiamondTopo(bw_path_a=bw_a, bw_path_b=bw_b)
    net = Mininet(
        topo=topo,
        switch=OVSKernelSwitch,
        link=TCLink,
        controller=None,
        autoSetMacs=False,
        autoStaticArp=True,
    )
    controller = RemoteController("c0", ip=ctrl_ip, port=ctrl_port)
    net.addController(controller)

    net.start()
    print_port_map(net)
    CLI(net)
    net.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Mininet Multi-Path Slicing Topology")
    parser.add_argument("--ctrl-ip", default="127.0.0.1", help="Controller IP")
    parser.add_argument("--ctrl-port", type=int, default=6633, help="Controller OpenFlow port")
    parser.add_argument("--bw-a", type=float, default=10.0, help="Path A bandwidth in Mbps")
    parser.add_argument("--bw-b", type=float, default=20.0, help="Path B bandwidth in Mbps")
    args = parser.parse_args()

    setLogLevel("info")
    run(ctrl_ip=args.ctrl_ip, ctrl_port=args.ctrl_port, bw_a=args.bw_a, bw_b=args.bw_b)
