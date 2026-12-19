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
v=$(tshark -r plc_ns.pcap -Y dnp3 -O dnp3 2>/dev/null)
echo "DNP3 link-header and data-chunk CRCs checked by Wireshark: $(grep -c 'checksum: 0x.* \[correct\]' <<<"$v") correct," \
  "$(grep -c 'checksum: 0x.* \[incorrect' <<<"$v") incorrect"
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
# a plaintext MSG would carry a known service type id (binary encoding ids:
# Read 631/634, Publish 826/829, CreateSession 461/464, ActivateSession
# 467/470, Browse 527/530, CreateMonitoredItems 751/754, CloseSession 473/476);
# with SignAndEncrypt the dissector only sees ciphertext.
ids=$(tshark -r opcua_ns.pcap -Y 'opcua.transport.type == "MSG" && opcua.servicenodeid.numeric' \
      -T fields -e opcua.servicenodeid.numeric 2>/dev/null | tr '\n' ' ')
known=0
for i in $ids; do case " 631 634 826 829 461 464 467 470 527 530 751 754 473 476 " in *" $i "*) known=$((known+1));; esac; done
echo "MSG frames carrying a known OPC UA service id in clear (0 = bodies encrypted): $known"
echo "(ids the dissector guessed from ciphertext: ${ids:-none})"
echo "MSG frames total: $(tshark -r opcua_ns.pcap -Y 'opcua.transport.type == "MSG"' 2>/dev/null | wc -l)"
} > decode.md
cat decode.md
