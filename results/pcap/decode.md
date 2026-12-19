# Packet capture decode (tshark 4.4.19.)

## plc_ns.pcap: DNP3 (port 20000)
```
     20 172.30.20.2 172.30.20.20 False 
     19 172.30.20.20 172.30.20.2 True 1
     18 172.30.20.2 172.30.20.20 False 129
```
DNP3 link-header and data-chunk CRCs checked by Wireshark: 456 correct, 0 incorrect

First DNP3 response, application layer as decoded by Wireshark:
```
Distributed Network Protocol 3.0
    Data Link Layer, Len: 69, From: 10, To: 1, PRM, Unconfirmed User Data
        Start Bytes: 0x0564
        Length: 69
        Control: 0x44 (PRM, Unconfirmed User Data)
            0... .... = Direction: Not set
            .1.. .... = Primary: Set
            ..0. .... = Frame Count Bit: Not set
            ...0 .... = Frame Count Valid: Not set
            .... 0100 = Control Function Code: Unconfirmed User Data (4)
        Destination: 1
        Source: 10
        Data Link Header checksum: 0xcff1 [correct]
        [Data Link Header Checksum Status: Good]
    Transport Control: 0xa4, Final(FIN, Sequence 36)
        1... .... = Final: Set
        .0.. .... = First: Not set
        ..10 0100 = Sequence: 36
    Data Chunks
        Data Chunk: 0
            Data Chunk: a4000000010000000001000000000100
            [Data Chunk length: 16]
            Data Chunk checksum: 0xa6b2 [correct]
            [Data Chunk Checksum Status: Good]
        Data Chunk: 1
            Data Chunk: 00000001000000000100000000010000
            [Data Chunk length: 16]
            Data Chunk checksum: 0xaf6e [correct]
            [Data Chunk Checksum Status: Good]
        Data Chunk: 2
            Data Chunk: 00000100000000010000000001000000
            [Data Chunk length: 16]
            Data Chunk checksum: 0xdd26 [correct]
            [Data Chunk Checksum Status: Good]
        Data Chunk: 3
            Data Chunk: 00010000000001000000000100000000
            [Data Chunk length: 16]
            Data Chunk checksum: 0x7183 [correct]
            [Data Chunk Checksum Status: Good]
    [2 DNP 3.0 AL Fragments (312 bytes): #457(249), #459(63)]
        [Frame: 457, payload: 0-248 (249 bytes)]
        [Frame: 459, payload: 249-311 (63 bytes)]
        [Fragment count: 2]
        [Reassembled DNP length: 312]
    Application Layer: (FIR, FIN, Sequence 7, Response)
        Application Control: 0xc7, First, Final(FIR, FIN, Sequence 7)
            1... .... = First: Set
            .1.. .... = Final: Set
            ..0. .... = Confirm: Not set
            ...0 .... = Unsolicited: Not set
            .... 0111 = Sequence: 7
        Function Code: Response (0x81)
        Internal Indications: 0x0208, Class 1 Data Available, Event Buffer Overflow
            0... .... .... .... = Device Restart: Not set
            .0.. .... .... .... = Device Trouble: Not set
            ..0. .... .... .... = Digital Outputs in Local: Not set
            ...0 .... .... .... = Time Sync Required: Not set
            .... 0... .... .... = Class 3 Data Available: Not set
            .... .0.. .... .... = Class 2 Data Available: Not set
            .... ..1. .... .... = Class 1 Data Available: Set
```

## plc_ns.pcap: Modbus/TCP function codes by source -> destination
```
    791 172.30.10.20 172.30.10.2 3
    791 172.30.10.20 172.30.10.2 2
    791 172.30.10.2 172.30.10.20 3
    791 172.30.10.2 172.30.10.20 2
    791 172.30.10.2 172.30.10.10 4
    791 172.30.10.2 172.30.10.10 2
    791 172.30.10.2 172.30.10.10 16
    791 172.30.10.2 172.30.10.10 15
    791 172.30.10.10 172.30.10.2 4
    791 172.30.10.10 172.30.10.2 2
    791 172.30.10.10 172.30.10.2 16
    791 172.30.10.10 172.30.10.2 15
    790 172.30.10.20 172.30.10.2 16
    790 172.30.10.2 172.30.10.20 16
    185 172.30.20.2 172.30.20.10 3
    185 172.30.20.10 172.30.20.2 3
      6 172.30.20.2 172.30.20.11 3
      6 172.30.20.11 172.30.20.2 3
      3 172.30.20.2 172.30.20.11 16
      3 172.30.20.11 172.30.20.2 16
```

## opcua_ns.pcap: OPC UA message types and security policy
```
    498 MSG 
      2 OPN http://opcfoundation.org/UA/SecurityPolicy#Basic256Sha256
      1 HEL 
      1 ACK 
```
MSG frames carrying a known OPC UA service id in clear (0 = bodies encrypted): 0
(ids the dissector guessed from ciphertext: 55761 25 160 193 )
MSG frames total: 498
