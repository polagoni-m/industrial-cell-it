#!/usr/bin/env bash
# Cross-check of results/pcap/enip_ns.pcap with tshark's ENIP/CIP dissectors
# (runs inside the capture image, which carries tshark).
set -uo pipefail
cd /pcap
f=enip_ns.pcap
{
echo "# EtherNet/IP capture decode (tshark $(tshark -v | head -1 | awk '{print $3}'), cross-check)"
echo
echo "## Encapsulation commands and CIP services by source -> destination"
echo '```'
tshark -r "$f" -Y 'enip && tcp' -T fields -E separator=' ' -e ip.src -e ip.dst -e enip.command -e cip.service 2>/dev/null \
  | sort | uniq -c | sort -rn
echo '```'
echo
echo "## Class 1 I/O datagrams per connection id (UDP 2222)"
echo '```'
tshark -r "$f" -Y 'udp.port == 2222' -T fields -E separator=' ' -e ip.src -e ip.dst -e enip.cpf.sai.connid 2>/dev/null \
  | sort | uniq -c | sort -rn
echo '```'
echo
echo "## Forward_Open request and reply as decoded by Wireshark"
echo '```'
for n in $(tshark -r "$f" -Y 'cip.service == 0x54 || cip.service == 0xd4' -T fields -e frame.number 2>/dev/null | head -2); do
  tshark -r "$f" -Y "frame.number == $n" -O cip,cipcm 2>/dev/null \
    | sed -n '/Common Industrial Protocol/,$p' | grep -vE '^\s*$' | head -45
done
echo '```'
echo
echo "## Forward_Close"
echo '```'
tshark -r "$f" -Y 'cip.service == 0x4e || cip.service == 0xce' -T fields -E separator=' ' -e frame.time_relative -e ip.src -e ip.dst -e cip.service -e cip.genstat 2>/dev/null
echo '```'
echo
echo "## Expert info (malformed packets would show here)"
echo '```'
tshark -r "$f" -q -z expert,warn 2>/dev/null | grep -vE '^\s*$' | head -20
echo '```'
} > enip_tshark.md
cat enip_tshark.md
