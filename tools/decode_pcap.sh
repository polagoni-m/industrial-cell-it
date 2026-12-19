#!/usr/bin/env bash
# Decode the captures with tshark (runs inside the capture image).
set -uo pipefail
cd /pcap
{
echo "# Packet capture decode (tshark $(tshark -v | head -1 | awk '{print $3}'))"
echo
echo "## plc_ns.pcap: DNP3 (port 20000)"
echo '```'
tshark -r plc_ns.pcap -Y dnp3 -T fields -E separator=' ' -e ip.src -e ip.dst -e dnp3.ctl.dir -e dnp3.al.func 2>/dev/null \
  | sort | uniq -c | sort -rn | head -20
echo '```'
echo "Frames with a DNP3 CRC error flagged by Wireshark: $(tshark -r plc_ns.pcap -Y 'dnp3 && _ws.expert.severity >= warning' 2>/dev/null | wc -l)"
echo
echo "First DNP3 response, application layer as decoded by Wireshark:"
echo '```'
n=$(tshark -r plc_ns.pcap -Y 'dnp3.al.func == 129' -T fields -e frame.number 2>/dev/null | head -1)
[ -n "$n" ] && tshark -r plc_ns.pcap -Y "frame.number == $n" -O dnp3 2>/dev/null | sed -n '/Distributed Network Protocol/,$p' | head -60
echo '```'
echo
echo "## plc_ns.pcap: Modbus/TCP function codes by source -> destination"
echo '```'
tshark -r plc_ns.pcap -Y 'mbtcp && modbus.func_code' -T fields -E separator=' ' -e ip.src -e ip.dst -e modbus.func_code 2>/dev/null \
  | sort | uniq -c | sort -rn | head -20
echo '```'
echo
echo "## opcua_ns.pcap: OPC UA message types and security policy"
echo '```'
tshark -r opcua_ns.pcap -Y opcua -T fields -E separator=' ' -e opcua.transport.type -e opcua.security.spu 2>/dev/null \
  | sort | uniq -c | sort -rn | head -20
echo '```'
echo "MSG frames whose service body Wireshark could decode (0 = all encrypted):" \
  "$(tshark -r opcua_ns.pcap -Y 'opcua.transport.type == "MSG" && opcua.servicenodeid.numeric' 2>/dev/null | wc -l)"
echo "MSG frames total: $(tshark -r opcua_ns.pcap -Y 'opcua.transport.type == "MSG"' 2>/dev/null | wc -l)"
} > decode.md
cat decode.md
