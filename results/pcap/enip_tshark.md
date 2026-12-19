# EtherNet/IP capture decode (tshark 4.4.19., cross-check)

## Encapsulation commands and CIP services by source -> destination
```
      1 172.30.10.40 172.30.10.2 0x006f 0xd4
      1 172.30.10.40 172.30.10.2 0x006f 0xce
      1 172.30.10.40 172.30.10.2 0x006f 0x81
      1 172.30.10.40 172.30.10.2 0x0065 
      1 172.30.10.2 172.30.10.40 0x006f 0x54
      1 172.30.10.2 172.30.10.40 0x006f 0x4e
      1 172.30.10.2 172.30.10.40 0x006f 0x01
      1 172.30.10.2 172.30.10.40 0x0066 
      1 172.30.10.2 172.30.10.40 0x0065 
```

## Class 1 I/O datagrams per connection id (UDP 2222)
```
    316 172.30.10.40 172.30.10.2 0x1602ac7f
    315 172.30.10.2 172.30.10.40 0xe70a0018
    163 172.30.10.40 172.30.10.2 0x4300ab01
    162 172.30.10.2 172.30.10.40 0xe70a0017
```

## Forward_Open request and reply as decoded by Wireshark
```
Common Industrial Protocol
    Service: Unknown Service (0x54) (Request)
        0... .... = Request/Response: Request (0x0)
        .101 0100 = Service: Unknown (0x54)
    Request Path Size: 2 words
    Request Path: Connection Manager, Instance: 0x01
        Path Segment: 0x20 (8-Bit Class Segment)
            001. .... = Path Segment Type: Logical Segment (1)
            ...0 00.. = Logical Segment Type: Class ID (0)
            .... ..00 = Logical Segment Format: 8-bit Logical Segment (0)
            Class: Connection Manager (0x06)
        Path Segment: 0x24 (8-Bit Instance Segment)
            001. .... = Path Segment Type: Logical Segment (1)
            ...0 01.. = Logical Segment Type: Instance ID (1)
            .... ..00 = Logical Segment Format: 8-bit Logical Segment (0)
            Instance: 0x01
CIP Connection Manager
    Service: Forward Open (Request)
        0... .... = Request/Response: Request (0x0)
        .101 0100 = Service: Forward Open (0x54)
    Command Specific Data
        ...0 .... = Priority: 0
        .... 1010 = Tick time: 10
        Time-out ticks: 14
        Actual Time Out: 14336ms
        O->T Network Connection ID: 0x00000000
        T->O Network Connection ID: 0x1602ac7f
        Connection Serial Number: 0xfb06
        Originator Vendor ID: Unknown (0x0000)
        Originator Serial Number: 0x1c170001
        Connection Timeout Multiplier: *16 (2)
        Reserved: 0x000000
        O->T RPI: 10.000ms
        O->T Network Connection Parameters: 0x480e
            0... .... .... .... = Redundant Owner: Non-Redundant (0)
            .10. .... .... .... = Connection Type: Point to Point (2)
            .... 10.. .... .... = Priority: Scheduled (2)
            .... ..0. .... .... = Connection Size Type: Fixed (0)
            .... ...0 0000 1110 = Connection Size: 14 bytes
        T->O RPI: 10.000ms
        T->O Network Connection Parameters: 0x480e
            0... .... .... .... = Redundant Owner: Non-Redundant (0)
            .10. .... .... .... = Connection Type: Point to Point (2)
            .... 10.. .... .... = Priority: Scheduled (2)
            .... ..0. .... .... = Connection Size Type: Fixed (0)
Common Industrial Protocol
    Service: Unknown Service (0x54) (Response)
        1... .... = Request/Response: Response (0x1)
        .101 0100 = Service: Unknown (0x54)
    Status: Success: 
        General Status: Success (0x00)
        Additional Status Size: 0 words
    [Request Path Size: 2 words]
    [Request Path: Connection Manager, Instance: 0x01]
        [Path Segment: 0x20 (8-Bit Class Segment)]
            [001. .... = Path Segment Type: Logical Segment (1)]
            [...0 00.. = Logical Segment Type: Class ID (0)]
            [.... ..00 = Logical Segment Format: 8-bit Logical Segment (0)]
            [Class: Connection Manager (0x06)]
        [Path Segment: 0x24 (8-Bit Instance Segment)]
            [001. .... = Path Segment Type: Logical Segment (1)]
            [...0 01.. = Logical Segment Type: Instance ID (1)]
            [.... ..00 = Logical Segment Format: 8-bit Logical Segment (0)]
            [Instance: 0x01]
CIP Connection Manager
    Service: Forward Open (Response)
        1... .... = Request/Response: Response (0x1)
        .101 0100 = Service: Forward Open (0x54)
    Command Specific Data
        O->T Network Connection ID: 0xe70a0018
        T->O Network Connection ID: 0x1602ac7f
        Connection Serial Number: 0xfb06
        Originator Vendor ID: Unknown (0x0000)
        Originator Serial Number: 0x1c170001
        O->T API: 10.000ms
        T->O API: 10.000ms
        Application Reply Size: 0 words
        Reserved: 0x00
        [Connection Information]
            [Connection Path Size: 7 words]
            [Route/Connection Path: Assembly, Instance: 0x97, Connection Point: 0x96, Connection Point: 0x64, [Data]]
                [Path Segment: 0x20 (8-Bit Class Segment)]
                    [001. .... = Path Segment Type: Logical Segment (1)]
                    [...0 00.. = Logical Segment Type: Class ID (0)]
                    [.... ..00 = Logical Segment Format: 8-bit Logical Segment (0)]
                    [Class: Assembly (0x04)]
                [Path Segment: 0x24 (8-Bit Instance Segment)]
                    [001. .... = Path Segment Type: Logical Segment (1)]
                    [...0 01.. = Logical Segment Type: Instance ID (1)]
                    [.... ..00 = Logical Segment Format: 8-bit Logical Segment (0)]
```

## Forward_Close
```
5.207586000 172.30.10.2 172.30.10.40 0x4e 
5.207683000 172.30.10.40 172.30.10.2 0xce 0x00
```

## Expert info (malformed packets would show here)
```
```
