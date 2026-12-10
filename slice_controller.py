"""
SDN-Based Dynamic QoS-Aware Network Slicing Controller (OpenFlow 1.3).
Supports three modes for project evaluation:
- baseline : Standard forwarding without slice queues or dynamic rerouting
- static   : Slice classification + fixed path/queue policy, no dynamic rerouting
- dynamic  : Slice classification + stats polling + congestion-triggered rerouting
"""

import os
import time
from os_ken.base import app_manager
from os_ken.controller import ofp_event
from os_ken.controller.handler import CONFIG_DISPATCHER, MAIN_DISPATCHER, set_ev_cls
from os_ken.lib import hub
from os_ken.lib.packet import arp, ethernet, ether_types, icmp, ipv4, packet, tcp, udp
from os_ken.ofproto import ofproto_v1_3


class SliceQoSController(app_manager.OSKenApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    # Port map from topo_slicing.py:
    # s1 (dpid=1): 1->h1(Crit), 2->h2(Video), 3->h3(IoT), 4->s2(Path A), 5->s3(Path B)
    # s2 (dpid=2): 1->s1, 2->s4
    # s3 (dpid=3): 1->s1, 2->s4
    # s4 (dpid=4): 1->h4(Crit Rx), 2->h5(Video Rx), 3->h6(IoT Rx), 4->s2(Path A), 5->s3(Path B)

    HOST_IP_TO_PORT_S4 = {
        "10.0.1.4": 1,
        "10.0.1.5": 2,
        "10.0.1.6": 3,
    }
    HOST_IP_TO_PORT_S1 = {
        "10.0.1.1": 1,
        "10.0.1.2": 2,
        "10.0.1.3": 3,
    }

    # Queue IDs configured via ovs-vsctl / tc HTB on trunk ports (0 = default/best-effort)
    SLICE_QUEUE = {
        "critical": 1,
        "video": 2,
        "iot": 3,
        "default": 0,
    }

    def __init__(self, *args, **kwargs):
        super(SliceQoSController, self).__init__(*args, **kwargs)
        self.mode = os.environ.get("SLICE_MODE", "dynamic").lower()
        self.congest_threshold = float(os.environ.get("CONGEST_THRESHOLD", "0.75"))
        self.bw_path_a_bps = float(os.environ.get("BW_PATH_A_MBPS", "10.0")) * 1e6

        self.datapaths = {}
        self.prev_tx_bytes = {}  # (dpid, port_no) -> (bytes, timestamp)
        self.path_a_congested = False

        # Active path assignment per slice ("A" -> via s2 port 4, "B" -> via s3 port 5)
        self.slice_path = {
            "critical": "A",
            "video": "A",
            "iot": "A",
        }

        self.logger.info(
            "SliceQoSController started in mode='%s' (congestion threshold=%.0f%%, Path A=%.1f Mbps)",
            self.mode,
            self.congest_threshold * 100,
            self.bw_path_a_bps / 1e6,
        )
        self.monitor_thread = hub.spawn(self._monitor_loop)

    @set_ev_cls(ofp_event.EventOFPStateChange, [CONFIG_DISPATCHER, MAIN_DISPATCHER])
    def _state_change_handler(self, ev):
        dp = ev.datapath
        if ev.state == MAIN_DISPATCHER:
            if dp.id not in self.datapaths:
                self.datapaths[dp.id] = dp
                self.logger.info("Switch connected: s%s (dpid=%s)", dp.id, dp.id)
        elif ev.state == CONFIG_DISPATCHER:
            self.datapaths[dp.id] = dp
        elif ev.state == "DEAD" and dp.id in self.datapaths:
            del self.datapaths[dp.id]

    def _install_table_miss(self, dp):
        ofp = dp.ofproto
        parser = dp.ofproto_parser
        match = parser.OFPMatch()
        actions = [parser.OFPActionOutput(ofp.OFPP_CONTROLLER, ofp.OFPCML_NO_BUFFER)]
        self._add_flow(dp, priority=0, match=match, actions=actions)

    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features_handler(self, ev):
        dp = ev.msg.datapath
        parser = dp.ofproto_parser

        # Priority-0 table-miss flow entry -> send unknown packets to controller
        self._install_table_miss(dp)

        # Install static transit rules on core switches s2 and s3
        if dp.id in (2, 3):
            self._add_flow(
                dp, priority=10,
                match=parser.OFPMatch(in_port=1),
                actions=[parser.OFPActionOutput(2)],
            )
            self._add_flow(
                dp, priority=10,
                match=parser.OFPMatch(in_port=2),
                actions=[parser.OFPActionOutput(1)],
            )

    def _add_flow(self, dp, priority, match, actions, idle_timeout=0, hard_timeout=0):
        ofp = dp.ofproto
        parser = dp.ofproto_parser
        inst = [parser.OFPInstructionActions(ofp.OFPIT_APPLY_ACTIONS, actions)]
        mod = parser.OFPFlowMod(
            datapath=dp,
            priority=priority,
            match=match,
            instructions=inst,
            idle_timeout=idle_timeout,
            hard_timeout=hard_timeout,
        )
        dp.send_msg(mod)

    def _classify_slice(self, src_ip, dst_ip, src_port, dst_port, is_icmp=False):
        """Classify BOTH forward traffic and reverse TCP ACKs / ICMP replies into slices."""
        if self.mode == "baseline":
            return "default"
        if (
            is_icmp
            or src_ip in ("10.0.1.1", "10.0.1.4")
            or dst_ip in ("10.0.1.1", "10.0.1.4")
            or src_port == 5201
            or dst_port == 5201
        ):
            return "critical"
        if (
            src_ip in ("10.0.1.2", "10.0.1.5")
            or dst_ip in ("10.0.1.2", "10.0.1.5")
            or src_port == 5202
            or dst_port == 5202
        ):
            return "video"
        if (
            src_ip in ("10.0.1.3", "10.0.1.6")
            or dst_ip in ("10.0.1.3", "10.0.1.6")
            or src_port == 5203
            or dst_port == 5203
        ):
            return "iot"
        return "default"

    def _queue_for_slice(self, slice_name, path):
        if self.mode == "baseline":
            return None
        # When offloaded to uncontested Path B in dynamic mode, use queue 0 (full Path B capacity)
        if self.mode == "dynamic" and path == "B":
            return 0
        return self.SLICE_QUEUE.get(slice_name, 0)

    def _path_for_slice(self, slice_name):
        return self.slice_path.get(slice_name, "A") if self.mode == "dynamic" else "A"

    def _resolve_out_port(self, dp_id, in_port, dst_ip, path):
        if dp_id == 1:
            if dst_ip in self.HOST_IP_TO_PORT_S1:
                return self.HOST_IP_TO_PORT_S1[dst_ip]
            if in_port in (1, 2, 3):
                return 4 if path == "A" else 5
        elif dp_id == 4:
            if dst_ip in self.HOST_IP_TO_PORT_S4:
                return self.HOST_IP_TO_PORT_S4[dst_ip]
            if in_port in (1, 2, 3):
                return 4 if path == "A" else 5
        return None

    def _handle_arp(self, dp, msg, in_port, arp_pkt):
        """Forward ARP explicitly via Path A without installing an in_port-only wildcard flow."""
        ofp = dp.ofproto
        parser = dp.ofproto_parser
        target_ip = arp_pkt.dst_ip

        out_port = self._resolve_out_port(dp.id, in_port, target_ip, path="A")
        if out_port is None:
            return

        actions = [parser.OFPActionOutput(out_port)]
        match = parser.OFPMatch(
            in_port=in_port,
            eth_type=ether_types.ETH_TYPE_ARP,
            arp_tpa=target_ip,
        )
        self._add_flow(dp, priority=15, match=match, actions=actions, idle_timeout=30)

        data = msg.data if msg.buffer_id == ofp.OFP_NO_BUFFER else None
        out = parser.OFPPacketOut(
            datapath=dp,
            buffer_id=msg.buffer_id,
            in_port=in_port,
            actions=actions,
            data=data,
        )
        dp.send_msg(out)

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def _packet_in_handler(self, ev):
        msg = ev.msg
        dp = msg.datapath
        ofp = dp.ofproto
        parser = dp.ofproto_parser
        in_port = msg.match["in_port"]

        p = packet.Packet(msg.data)
        eth_pkt = p.get_protocol(ethernet.ethernet)
        if not eth_pkt or eth_pkt.ethertype == ether_types.ETH_TYPE_LLDP:
            return

        arp_pkt = p.get_protocol(arp.arp)
        if arp_pkt:
            self._handle_arp(dp, msg, in_port, arp_pkt)
            return

        ip_pkt = p.get_protocol(ipv4.ipv4)
        if not ip_pkt:
            return

        tcp_pkt = p.get_protocol(tcp.tcp)
        udp_pkt = p.get_protocol(udp.udp)
        icmp_pkt = p.get_protocol(icmp.icmp)

        src_ip = ip_pkt.src
        dst_ip = ip_pkt.dst
        src_port = tcp_pkt.src_port if tcp_pkt else (udp_pkt.src_port if udp_pkt else None)
        dst_port = tcp_pkt.dst_port if tcp_pkt else (udp_pkt.dst_port if udp_pkt else None)

        slice_name = self._classify_slice(
            src_ip, dst_ip, src_port, dst_port, is_icmp=bool(icmp_pkt)
        )
        path = self._path_for_slice(slice_name)
        queue_id = self._queue_for_slice(slice_name, path)

        out_port = self._resolve_out_port(dp.id, in_port, dst_ip, path)
        if out_port is None:
            return

        actions = []
        # CRITICAL FIX: Only apply OFPActionSetQueue on trunk ports (4 or 5) where HTB queues exist!
        # Applying SetQueue on host-facing ports (1, 2, 3) with no QoS configured drops packets.
        if queue_id is not None and queue_id > 0 and out_port in (4, 5):
            actions.append(parser.OFPActionSetQueue(queue_id))
        actions.append(parser.OFPActionOutput(out_port))

        match_kwargs = {
            "in_port": in_port,
            "eth_type": ether_types.ETH_TYPE_IP,
            "ipv4_src": src_ip,
            "ipv4_dst": dst_ip,
        }
        if tcp_pkt:
            match_kwargs["ip_proto"] = 6
            match_kwargs["tcp_src"] = tcp_pkt.src_port
            match_kwargs["tcp_dst"] = tcp_pkt.dst_port
        elif udp_pkt:
            match_kwargs["ip_proto"] = 17
            match_kwargs["udp_src"] = udp_pkt.src_port
            match_kwargs["udp_dst"] = udp_pkt.dst_port
        elif icmp_pkt:
            match_kwargs["ip_proto"] = 1

        match = parser.OFPMatch(**match_kwargs)

        # Critical flows stay at priority=30 (never deleted on reroute);
        # Video & IoT use priority=20 so they can be cleanly rerouted.
        flow_priority = 30 if slice_name == "critical" else 20
        self._add_flow(dp, priority=flow_priority, match=match, actions=actions, idle_timeout=15)

        data = msg.data if msg.buffer_id == ofp.OFP_NO_BUFFER else None
        out = parser.OFPPacketOut(
            datapath=dp,
            buffer_id=msg.buffer_id,
            in_port=in_port,
            actions=actions,
            data=data,
        )
        dp.send_msg(out)

    def _monitor_loop(self):
        while True:
            for dp in list(self.datapaths.values()):
                self._request_port_stats(dp)
            hub.sleep(2)

    def _request_port_stats(self, dp):
        ofp = dp.ofproto
        parser = dp.ofproto_parser
        req = parser.OFPPortStatsRequest(dp, 0, ofp.OFPP_ANY)
        dp.send_msg(req)

    @set_ev_cls(ofp_event.EventOFPPortStatsReply, MAIN_DISPATCHER)
    def _port_stats_reply_handler(self, ev):
        dp = ev.msg.datapath
        now = time.time()

        for stat in ev.msg.body:
            port_no = stat.port_no
            if port_no > 0xFFFFFF00:
                continue
            key = (dp.id, port_no)
            if key in self.prev_tx_bytes:
                prev_bytes, prev_ts = self.prev_tx_bytes[key]
                dt = max(now - prev_ts, 1e-3)
                bps = ((stat.tx_bytes - prev_bytes) * 8.0) / dt

                # Monitor Path A bottleneck link: s1 port 4 (s1 -> s2)
                if dp.id == 1 and port_no == 4:
                    util = bps / self.bw_path_a_bps
                    self.logger.info(
                        "[%s] s1-eth4 (Path A) rate=%.2f Mbps / %.1f Mbps (util=%.1f%%)",
                        self.mode,
                        bps / 1e6,
                        self.bw_path_a_bps / 1e6,
                        util * 100.0,
                    )
                    if self.mode == "dynamic":
                        self._evaluate_congestion(util)

            self.prev_tx_bytes[key] = (stat.tx_bytes, now)

    def _evaluate_congestion(self, util):
        if util >= self.congest_threshold and not self.path_a_congested:
            self.path_a_congested = True
            self.slice_path["video"] = "B"
            self.slice_path["iot"] = "B"
            self.logger.warning(
                "CONGESTION DETECTED on Path A (util=%.1f%% >= %.0f%%)! Rerouting Video & IoT slices to Path B (s3).",
                util * 100.0,
                self.congest_threshold * 100.0,
            )
            self._clear_reroutable_flows()
        elif util < (self.congest_threshold * 0.5) and self.path_a_congested:
            self.path_a_congested = False
            self.slice_path["video"] = "A"
            self.slice_path["iot"] = "A"
            self.logger.info(
                "Path A relieved (util=%.1f%%). Restoring default slice paths.",
                util * 100.0,
            )
            self._clear_reroutable_flows()

    def _clear_reroutable_flows(self):
        """
        Delete ONLY Video & IoT flows on s1 and s4 while preserving the priority-0
        table-miss rule and priority-30 Critical slice flows.
        """
        for dpid in (1, 4):
            dp = self.datapaths.get(dpid)
            if not dp:
                continue
            ofp = dp.ofproto
            parser = dp.ofproto_parser

            # Match only Video (10.0.1.2 <-> 10.0.1.5) and IoT (10.0.1.3 <-> 10.0.1.6) IPv4 flows
            reroutable_pairs = [
                ("10.0.1.2", "10.0.1.5"),
                ("10.0.1.5", "10.0.1.2"),
                ("10.0.1.3", "10.0.1.6"),
                ("10.0.1.6", "10.0.1.3"),
            ]
            for src_ip, dst_ip in reroutable_pairs:
                match = parser.OFPMatch(
                    eth_type=ether_types.ETH_TYPE_IP,
                    ipv4_src=src_ip,
                    ipv4_dst=dst_ip,
                )
                mod = parser.OFPFlowMod(
                    datapath=dp,
                    command=ofp.OFPFC_DELETE,
                    out_port=ofp.OFPP_ANY,
                    out_group=ofp.OFPG_ANY,
                    match=match,
                )
                dp.send_msg(mod)

            # Safety guarantee: ensure priority-0 table-miss rule is always present
            self._install_table_miss(dp)