# SAT checklist (template, NOT executed)

The FAT in `results/fat/FAT_report.md` was executed automatically against the
simulation. A site acceptance test needs real equipment; this project has
none, so the items below are a template showing what a SAT would add on top
of the FAT. None of them has been performed.

| ID | Item | Why the FAT cannot cover it |
|---|---|---|
| SAT-01 | Point-to-point I/O check from each field device to the PLC tag (wire, terminal, polarity, 4-20 mA scaling) | FAT drives simulated inputs through an API |
| SAT-02 | E-stop and guard circuits validated through the safety relay / robot safety inputs, stop category and stopping distance measured | simulated E-stop; the robot stop is a software stop |
| SAT-03 | Robot TCP, pick/place positions and payload taught on the real cell, reach and collision check | URSim simulator has no cell model |
| SAT-04 | Conveyor speed calibration and photo-eye alignment | plant model |
| SAT-05 | Network as installed: firewall rule review on the real appliance, switch port security, time sync | Docker networks on one PC |
| SAT-06 | MES / historian integration with site systems (real ERP orders, site database) | demo database and REST API |
| SAT-07 | Performance run at rated speed for an agreed duration, OEE agreed with the customer | simulated run times |
| SAT-08 | Operator training and documentation hand-over | - |
| SAT-09 | EtherNet/IP with the real drive: EDS file and electronic key, RPI and timeout multiplier agreed for the installed switch, network load and multicast/IGMP review, comm-loss fault action of the drive checked on the motor | drive adapter is OpENer with a speed-ramp model on one PC; no real drive, no ODVA conformance test |
