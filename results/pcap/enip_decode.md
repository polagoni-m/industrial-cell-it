# EtherNet/IP capture decode (own decoder)

## enip_ns.pcap: EtherNet/IP decoded with cell/enip/pcap.py

Explicit messages and ListIdentity in capture order (t in ms from the first packet):

| t (ms) | from -> to | | command | decoded |
|---|---|---|---|---|
| 5207.586 | 172.30.10.2 -> 172.30.10.40 | tcp | SendRRData | {"service": "Forward_Close", "path": [["class", 6], ["instance", 1]]} |
| 5207.683 | 172.30.10.40 -> 172.30.10.2 | tcp | SendRRData | {"service": "Forward_Close reply", "status": "0x00 success"} |
| 5207.999 | 172.30.10.2 -> 172.30.10.40 | tcp | UnRegisterSession | {} |
| 5407.872 | 172.30.10.2 -> 172.30.10.40 | tcp | RegisterSession | {} |
| 5407.932 | 172.30.10.40 -> 172.30.10.2 | tcp | RegisterSession | {} |
| 5408.145 | 172.30.10.2 -> 172.30.10.40 | tcp | SendRRData | {"service": "Get_Attributes_All", "path": [["class", 1], ["instance", 1]]} |
| 5408.260 | 172.30.10.40 -> 172.30.10.2 | tcp | SendRRData | {"service": "Get_Attributes_All reply", "status": "0x00 success"} |
| 5408.372 | 172.30.10.2 -> 172.30.10.40 | tcp | SendRRData | {"service": "Forward_Open", "path": [["class", 4], ["instance", 151], ["conn_point", 150], ["conn_point", 100], ["data", 4]], "o_t_rpi_us": 10000, "t_o_rpi_us": 10000, "o_t_params": {"redundant_owner": false, "type": "p2p", "priority": "scheduled", "variable": false, "size": 14}, "t_o_params": {"redundant_owner": false, "type": "p2p", "priority": "scheduled", "variable": false, "size": 14}, "t_o_conn_id": 369273983, "conn_serial": 64262, "timeout_multiplier": 16, "transport": 1} |
| 5408.482 | 172.30.10.40 -> 172.30.10.2 | tcp | SendRRData | {"service": "Forward_Open reply", "status": "0x00 success", "o_t_conn_id": 3876192280, "t_o_conn_id": 369273983, "o_t_api_us": 10000, "t_o_api_us": 10000} |

Class 1 I/O datagrams (UDP 2222): 956; first 4 per connection id (direction "unknown" and run/idle "?" = opened before the capture started):

| t (ms) | from -> to | conn id | encap seq | CIP seq | run/idle | data |
|---|---|---|---|---|---|---|
| 0.000 | 172.30.10.40 -> 172.30.10.2 | 0x4300AB01 | 420 | 420 | ? | 18 00 00 00 8c 2f ab 61 01 00 56 2f |
| 5.579 | 172.30.10.2 -> 172.30.10.40 | 0xE70A0017 | 420 | 420 | ? | 01 00 00 00 00 00 f4 01 ab 61 00 00 |
| 9.926 | 172.30.10.40 -> 172.30.10.2 | 0x4300AB01 | 421 | 421 | ? | 18 00 00 00 8d 2f ab 61 01 00 57 2f |
| 15.617 | 172.30.10.2 -> 172.30.10.40 | 0xE70A0017 | 421 | 421 | ? | 01 00 00 00 00 00 f4 01 ab 61 00 00 |
| 19.942 | 172.30.10.40 -> 172.30.10.2 | 0x4300AB01 | 422 | 422 | ? | 18 00 00 00 8e 2f ab 61 01 00 58 2f |
| 25.619 | 172.30.10.2 -> 172.30.10.40 | 0xE70A0017 | 422 | 422 | ? | 01 00 00 00 00 00 f4 01 ab 61 00 00 |
| 30.043 | 172.30.10.40 -> 172.30.10.2 | 0x4300AB01 | 423 | 423 | ? | 18 00 00 00 8f 2f ab 61 01 00 59 2f |
| 35.612 | 172.30.10.2 -> 172.30.10.40 | 0xE70A0017 | 423 | 423 | ? | 01 00 00 00 00 00 f4 01 ab 61 00 00 |
| 5409.604 | 172.30.10.40 -> 172.30.10.2 | 0x1602AC7F | 1 | 1 | - | 18 00 00 00 2f 30 b8 61 01 00 f8 2f |
| 5415.480 | 172.30.10.2 -> 172.30.10.40 | 0xE70A0018 | 1 | 1 | 0 | 00 00 00 00 00 00 00 00 |
| 5418.812 | 172.30.10.40 -> 172.30.10.2 | 0x1602AC7F | 2 | 2 | - | 08 00 00 00 30 30 00 00 01 00 f9 2f |
| 5425.782 | 172.30.10.2 -> 172.30.10.40 | 0xE70A0018 | 2 | 2 | 0 | 00 00 00 00 00 00 00 00 |
| 5428.069 | 172.30.10.40 -> 172.30.10.2 | 0x1602AC7F | 3 | 3 | - | 08 00 00 00 31 30 00 00 01 00 fa 2f |
| 5434.723 | 172.30.10.2 -> 172.30.10.40 | 0xE70A0018 | 3 | 3 | 0 | 00 00 00 00 00 00 00 00 |
| 5438.085 | 172.30.10.40 -> 172.30.10.2 | 0x1602AC7F | 4 | 4 | - | 08 00 00 00 32 30 00 00 01 00 fb 2f |
| 5445.621 | 172.30.10.2 -> 172.30.10.40 | 0xE70A0018 | 4 | 4 | 0 | 00 00 00 00 00 00 00 00 |

Per-direction timing from capture timestamps:

```
{
 "unknown 0x4300AB01": {
  "direction": "unknown",
  "src": "172.30.10.40",
  "dst": "172.30.10.2",
  "packets": 163,
  "duration_s": 5.203,
  "lost_by_sequence": 0,
  "duplicates": 0,
  "data_bytes": 12,
  "first_run_idle": null,
  "clock_steps": {
   "count": 1,
   "total_s": 3.593
  },
  "interval_ms": {
   "mean": 10.0024,
   "std": 0.0799,
   "min": 9.527,
   "p50": 10.002,
   "p99": 10.305,
   "p999": 10.465,
   "max": 10.465
  },
  "intervals_over_1_5_rpi": 0
 },
 "unknown 0xE70A0017": {
  "direction": "unknown",
  "src": "172.30.10.2",
  "dst": "172.30.10.40",
  "packets": 162,
  "duration_s": 5.192,
  "lost_by_sequence": 0,
  "duplicates": 0,
  "data_bytes": 12,
  "first_run_idle": null,
  "clock_steps": {
   "count": 1,
   "total_s": 3.592
  },
  "interval_ms": {
   "mean": 10.0006,
   "std": 0.0373,
   "min": 9.915,
   "p50": 10.0,
   "p99": 10.075,
   "p999": 10.075,
   "max": 10.075
  },
  "intervals_over_1_5_rpi": 0
 },
 "T->O 0x1602AC7F": {
  "direction": "T->O",
  "src": "172.30.10.40",
  "dst": "172.30.10.2",
  "packets": 316,
  "duration_s": 3.149,
  "lost_by_sequence": 0,
  "duplicates": 0,
  "data_bytes": 12,
  "first_run_idle": null,
  "clock_steps": {
   "count": 0,
   "total_s": 0
  },
  "interval_ms": {
   "mean": 9.998,
   "std": 0.6502,
   "min": 8.891,
   "p50": 10.0,
   "p99": 11.07,
   "p999": 11.115,
   "max": 11.115
  },
  "intervals_over_1_5_rpi": 0
 },
 "O->T 0xE70A0018": {
  "direction": "O->T",
  "src": "172.30.10.2",
  "dst": "172.30.10.40",
  "packets": 315,
  "duration_s": 3.139,
  "lost_by_sequence": 0,
  "duplicates": 0,
  "data_bytes": 8,
  "first_run_idle": 0,
  "clock_steps": {
   "count": 0,
   "total_s": 0
  },
  "interval_ms": {
   "mean": 9.9972,
   "std": 0.1033,
   "min": 8.941,
   "p50": 10.001,
   "p99": 10.083,
   "p999": 10.898,
   "max": 10.898
  },
  "intervals_over_1_5_rpi": 0
 }
}
```
