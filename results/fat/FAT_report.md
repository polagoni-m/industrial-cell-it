# Factory Acceptance Test report - simulated pick cell

System under test: OpenPLC soft PLC (IEC 61131-3 ST) + Python plant simulator + URSim simulator (UR5e) + OPC UA server, Modbus allow-list gateway, PostgreSQL historian, MES, DNP3 master, all in Docker on one PC. This is a FAT of a simulation: no physical equipment was tested.

Executed: 2026-12-19T03:06:28.723272+00:00 (duration 283.0 s), automated harness `tests/system` run in the `fat` container.
Result: **26 / 26 items passed**, 0 failed, 0 skipped.
Evidence: `results/fat/junit.xml` (sha256 `4bda48090d6578c1...`), `results/fat/measurements.json`.

| ID | Checklist item / acceptance criterion | Result | Time (s) | Measured |
|---|---|---|---|---|
| FAT-AL-01 | Trip alarms latch, stop the cell, and reset only once the cause is cleared. (fault0-M1_OVERLOAD-False-True) | PASS | 3.2 | FAT-AL-01_M1_OVERLOAD_trip_ms=23.4, FAT-AL-01_latched_after_reset_while_cause_present=True |
| FAT-AL-02 | Trip alarms latch, stop the cell, and reset only once the cause is cleared. (fault1-M1_NO_FEEDBACK-True-False) | PASS | 4.3 | FAT-AL-02_M1_NO_FEEDBACK_trip_ms=1012.1, FAT-AL-02_latched_after_reset_while_cause_present=False |
| FAT-AL-03 | Trip alarms latch, stop the cell, and reset only once the cause is cleared. (fault2-IO_COMM_LOST-False-True) | PASS | 4.1 | FAT-AL-03_IO_COMM_LOST_trip_ms=1008.9, FAT-AL-03_latched_after_reset_while_cause_present=True |
| FAT-AL-04 | Feeder empty is a non-latching warning: the cell waits and continues when parts return. | PASS | 18.6 | final=COMPLETE, good=4, scrap=0, warning_seen=True |
| FAT-COM-01 | DNP3: the SCADA master's latest poll of the OpenPLC outstation agrees with the PLC's Modbus/%MW values. | PASS | 4.4 | dnp3_guard_closed=False, dnp3_poll=299, dnp3_recipe=900, dnp3_state=0, iin=0x0208, n_points=96, plc_recipe=900, plc_state=0, rtt_ms=0.68 |
| FAT-COM-02 | Historian: every configured tag has stored rows, the newest heartbeat row is under 7 s old (deadband 50 counts = 5 s), and the deadband stores under a third of the values received. | PASS | 0.0 | heartbeat_lag_s=5.38, heartbeat_received=2726, heartbeat_stored=48, tags=20, tags_without_rows=0 |
| FAT-COM-03 | Gateway parser does not forward a malformed frame (length field lie): no reply within 3 s, connection closed or held. | PASS | 3.0 | response=74696d656f7574 |
| FAT-ES-01 | E-stop while the robot moves: PLC goes to ESTOP, conveyor drive off, robot permit drops and the robot stops (5 repeats). | PASS | 62.6 | estop_to_robot_stopped_ms_max=203.0, estop_to_robot_stopped_ms_median=192.6 |
| FAT-ES-02 | Reset is refused while the E-stop is pressed; after release + reset + start the robot recovers and the order completes. | PASS | 30.1 | final=COMPLETE, good=4, reset_refused_while_pressed=True, scrap=0 |
| FAT-ES-03 | E-stop while the conveyor runs: PLC drops the drive run output (measured at the I/O node), 5 repeats. | PASS | 10.6 | max_ms=37.311, median_ms=31.526 |
| FAT-IL-01 | Start is refused while the guard door is open; the robot permit is withdrawn. | PASS | 2.6 | conveyor_run=False, state_after_start=IDLE |
| FAT-IL-02 | The conveyor never runs while the robot is in the pick zone (robot steps 10..30), sampled over a 4-part order. | PASS | 18.5 | final_state=COMPLETE, samples=1648, samples_robot_in_zone=589, violations=0 |
| FAT-IL-03 | Recipe download is validated in the PLC: out-of-range, bad checksum and download-while-running are rejected. | PASS | 7.2 | active_recipe_after=902 |
| FAT-IO-01 | Every plant digital input that can be driven from the field side reaches the PLC input image. | PASS | 2.4 | max_ms=26.9, median_ms=16.4, points_checked=8, samples=16 |
| FAT-IO-02 | PLC outputs reach the field: stack light follows state (amber idle, red on fault), horn pulses on a new trip. | PASS | 1.5 | fault_to_red_lamp_ms=46.6 |
| FAT-IO-03 | Robot interface: robot heartbeat, status and permit registers exchanged with the PLC over Modbus. | PASS | 1.8 | permit=1, robot_status=1 |
| FAT-IO-04 | Analog: belt speed reference from the recipe reaches the drive and the measured speed returns to the PLC. | PASS | 12.1 | plant_speed=500.0, plc_speed=500, speed_ref=500 |
| FAT-MES-01 | Work order via the MES REST API: release downloads the recipe through the gateway, start runs the cell, the MES closes the order with counts matching the bins. | PASS | 23.3 | good=4, release_ms=118.1, scrap=1, second_release_status=409, state=COMPLETED |
| FAT-RB-01 | Handshake: each part gets one command; parts passing inspection go to the good bin, failing parts to the reject bin. | PASS | 18.5 | good=2, last_cycle_ms=7000, picks=4, scrap=2 |
| FAT-RB-02 | Robot too slow (speed slider at 5 %): ROBOT_TIMEOUT trips after the recipe pick timeout (5.0 s) while the heartbeat stays alive. | PASS | 12.2 | command_to_timeout_s=4.97, heartbeat_lost=False, state=FAULTED |
| FAT-RB-03 | Robot program stopped mid-order: ROBOT_HEARTBEAT_LOST within 1.5 s; after program restart, reset and start the order completes. | PASS | 19.5 | final=COMPLETE, good=3, scrap=0, stop_to_alarm_s=1.106 |
| FAT-RB-04 | Guard opened while the robot carries a part: robot aborts, recovery drops the part in the reject bin, counts stay consistent. | PASS | 18.5 | final=COMPLETE, good=2, part_held_at_abort=True, scrap=1 |
| FAT-SEC-01 | Modbus gateway: allowed reads/recipe writes pass; output, coil and status writes are refused with an exception and logged; the PLC is unchanged. | PASS | 1.7 | allowed_read=True, audit_chain_ok=True, audit_denies_total=25, audit_records=7716 |
| FAT-SEC-02 | The PLC's Modbus server is not reachable on its field-side address (host firewall drops it) while the control-side address answers. | PASS | 1.5 |  |
| FAT-SEC-03 | OPC UA: no unsecured endpoint, untrusted client certificate and wrong password refused, trusted client reads, writes refused. | PASS | 0.3 | none_policy=UaError:No matching endpoints: 1, http://opcfoundation.org/UA/Securi, trusted_read=0, untrusted_cert=BadCertificateUntrusted:The certificate is not  |
| FAT-SEC-04 | Zone reachability matrix measured by single-zone probes matches the zones/conduits model (no forbidden flow open, every conduit open). | PASS | 0.0 | flows_tested=68, measured_at=2026-12-19 03:06:14 UTC, open_expected=12, open_measured=12, violations=0 |

## Punch list

None open.

## Sign-off

| Role | Name | Signature | Date |
|---|---|---|---|
| Integrator (test executed by) | | | |
| Customer witness | | | |

SAT items (site I/O, wiring, safety validation, network on the real plant) are listed in `docs/sat_checklist.md` and are NOT covered by this simulated FAT.
