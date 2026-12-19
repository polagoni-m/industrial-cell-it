(* ==========================================================================
   File    : 10_prg_pick_cell.st
   Content : PRG_PickCell - conveyor feed + robot pick/place cell

   Scan order
     1. inputs, edges, heartbeats
     2. commands (MES/HMI %MW20, push buttons) and recipe download (%MW30..37)
     3. alarms (latched trips + warnings), reset
     4. cell state machine  IDLE / STARTING / RUNNING / STOPPING / COMPLETE /
                            FAULTED / ESTOP
     5. conveyor sequence   CvStep: release one part, transport to the pick
                            photo-eye, stop, settle, latch the inspection result
     6. robot sequence      RbSeq: Modbus handshake with the robot program
                            (cmd seq/code -> status/ack seq), timeout watchdog
     7. outputs with interlocks, stack light, status words, SCADA summary

   Interlocks (enforced in step 7 regardless of the sequences)
     - conveyor runs only with E-stop OK, guard closed, overload OK, no latched
       alarm, and NOT while the robot is in the pick zone (robot steps 10..30)
     - robot permit (register 130) = E-stop OK AND guard closed AND no latched
       E-stop/guard alarm; the robot program aborts its motion when it drops
     - conveyor runs and the cell starts only while the EtherNet/IP drive link
       is healthy (scanner connection running, scanner heartbeat and drive
       update counter moving) and the drive reports READY; losing the link
       while running latches ENIP_COMM_LOST (cell FAULTED, conveyor off)

   EtherNet/IP conveyor drive M1 (%MW40..47): the PLC writes the drive
   command words, the EtherNet/IP scanner (cell/enip/scanner.py, in the PLC's
   network namespace) sends them to the drive as Class 1 O->T data and writes
   the drive's T->O status back. The hardwired run output Q_M1Run stays on the
   remote I/O as the drive enable.

   NOT safety-rated: in a real cell the E-stop removes drive and robot power
   through a safety relay / safety PLC; the PLC only monitors it.
   ========================================================================== *)
PROGRAM PRG_PickCell
  VAR
    (* ---- plant remote I/O (device0) ---- *)
    I_EStopOk      AT %IX100.0 : BOOL;
    I_GuardClosed  AT %IX100.1 : BOOL;
    I_M1RunFb      AT %IX100.2 : BOOL;
    I_PeEntry      AT %IX100.3 : BOOL;
    I_PePick       AT %IX100.4 : BOOL;
    I_VisionOk     AT %IX100.5 : BOOL;
    I_PbStart      AT %IX100.6 : BOOL;
    I_PbStop       AT %IX100.7 : BOOL;
    I_PbReset      AT %IX101.0 : BOOL;
    I_M1OlOk       AT %IX101.1 : BOOL;
    I_FeederAvail  AT %IX101.2 : BOOL;
    I_M1Speed       AT %IW100 : INT;
    I_PartsReleased AT %IW101 : INT;
    I_IoHeartbeat   AT %IW102 : INT;
    I_PartTemp      AT %IW103 : INT;
    Q_M1Run        AT %QX100.0 : BOOL;
    Q_FeederRel    AT %QX100.1 : BOOL;
    Q_LampGreen    AT %QX100.2 : BOOL;
    Q_LampAmber    AT %QX100.3 : BOOL;
    Q_LampRed      AT %QX100.4 : BOOL;
    Q_Horn         AT %QX100.5 : BOOL;
    Q_M1SpeedSp    AT %QW100 : INT;
    Q_Spare1       AT %QW101 : INT;

    (* ---- robot controller (device1) ---- *)
    I_RbGripper    AT %IX102.0 : BOOL;
    I_RbStatus     AT %IW104 : INT;
    I_RbAckSeq     AT %IW105 : INT;
    I_RbHeartbeat  AT %IW106 : INT;
    I_RbStep       AT %IW107 : INT;
    I_RbDoneCount  AT %IW108 : INT;
    Q_RbCmdSeq     AT %QW102 : INT;
    Q_RbCmdCode    AT %QW103 : INT;
    Q_RbPermit     AT %QW104 : INT;

    (* ---- SCADA summary points (DNP3 BO 0..5 / AO 0..7) ---- *)
    Q_ScRunning      AT %QX0.0 : BOOL;
    Q_ScFaulted      AT %QX0.1 : BOOL;
    Q_ScEstop        AT %QX0.2 : BOOL;
    Q_ScRobotBusy    AT %QX0.3 : BOOL;
    Q_ScComplete     AT %QX0.4 : BOOL;
    Q_ScAlarmLatched AT %QX0.5 : BOOL;
    Q_ScState     AT %QW0 : INT;
    Q_ScGood      AT %QW1 : INT;
    Q_ScScrap     AT %QW2 : INT;
    Q_ScCycleMs   AT %QW3 : INT;
    Q_ScAlarms    AT %QW4 : INT;
    Q_ScRecipe    AT %QW5 : INT;
    Q_ScWo        AT %QW6 : INT;
    Q_ScHeartbeat AT %QW7 : INT;

    (* ---- PLC Modbus server: status block %MW0..17 ---- *)
    H_State         AT %MW0  : INT;
    H_Step          AT %MW1  : INT;
    H_Alarms        AT %MW2  : WORD;
    H_AlarmsLatched AT %MW3  : WORD;
    H_Good          AT %MW4  : INT;
    H_Scrap         AT %MW5  : INT;
    H_Picks         AT %MW6  : INT;
    H_LastCycleMs   AT %MW7  : INT;
    H_RbStatus      AT %MW8  : INT;
    H_RecipeActive  AT %MW9  : INT;
    H_RecipeStatus  AT %MW10 : INT;
    H_WoActive      AT %MW11 : INT;
    H_Heartbeat     AT %MW12 : INT;
    H_Speed         AT %MW13 : INT;
    H_DiImage       AT %MW14 : WORD;
    H_DoImage       AT %MW15 : WORD;
    H_TargetQty     AT %MW16 : INT;
    H_RbStep        AT %MW17 : INT;
    (* command block *)
    H_Cmd           AT %MW20 : WORD;
    (* recipe download block *)
    H_RcpId         AT %MW30 : INT;
    H_RcpSpeed      AT %MW31 : INT;
    H_RcpQty        AT %MW32 : INT;
    H_RcpPickTo     AT %MW33 : INT;
    H_RcpRejectBad  AT %MW34 : INT;
    H_RcpWo         AT %MW35 : INT;
    H_RcpChecksum   AT %MW36 : WORD;
    H_RcpReq        AT %MW37 : INT;
    (* EtherNet/IP conveyor drive, bridged by the scanner *)
    H_EipCtl        AT %MW40 : WORD;   (* -> drive: bit0 run, bit1 fault reset *)
    H_EipSpeedRef   AT %MW41 : INT;    (* -> drive: speed reference, mm/s     *)
    H_EipStatus     AT %MW42 : WORD;   (* <- drive status word (bit0 READY)   *)
    H_EipSpeedAct   AT %MW43 : INT;    (* <- drive actual speed, mm/s         *)
    H_EipConn       AT %MW44 : INT;    (* <- scanner: 1 = I/O connection runs *)
    H_EipScanHb     AT %MW45 : INT;    (* <- scanner heartbeat                *)
    H_EipDriveCnt   AT %MW46 : INT;    (* <- drive status update counter      *)
    H_EipFault      AT %MW47 : INT;    (* <- drive fault code                 *)
  END_VAR

  VAR
    (* state *)
    State    : INT := 0;
    CvStep   : INT := 0;
    RbSeq    : INT := 0;
    CmdSeq   : INT := 0;
    CmdCode  : INT := 0;
    (* active recipe *)
    RcpSpeed     : INT := 0;
    RcpQty       : INT := 0;
    RcpPickTo    : TIME := T#30s;
    RcpRejectBad : BOOL := TRUE;
    RecipeOk     : BOOL := FALSE;
    (* part tracking *)
    PartOnBelt   : BOOL := FALSE;   (* released, not yet at the pick eye *)
    PartAtPick   : BOOL := FALSE;   (* stopped at pick, inspected       *)
    PartGood     : BOOL := FALSE;   (* inspection result of PartAtPick  *)
    BeltRelMs    : DINT := 0;       (* clock at release of PartOnBelt   *)
    PickRelMs    : DINT := 0;       (* clock at release of PartAtPick   *)
    RbRelMs      : DINT := 0;       (* release time of the part the robot holds *)
    NowMs        : DINT := 0;
    CycleMs      : DINT := 0;
    InProcess    : INT := 0;
    (* commands *)
    CmdStart, CmdStop, CmdReset, CmdClearTrack : BOOL;
    StopReq      : BOOL := FALSE;
    StartPermissive : BOOL;
    RobotInPickZone : BOOL;
    RobotReady   : BOOL;
    (* alarms *)
    AlmCond      : WORD;
    AlmLatched   : WORD := WORD#0;
    AlmWarn      : WORD;
    AlmNewEdge   : BOOL;
    PrevLatched  : WORD := WORD#0;
    TripMask     : WORD := WORD#16#1CFF;  (* bits 0..7, 10, 11, 12 latch *)
    (* recipe check *)
    SumD         : DINT;
    Chk          : WORD;
    (* timers / edges / watchdogs *)
    tonTick      : TON;
    tonBoot      : TON;               (* I/O settle time after PLC start *)
    tonClock     : TON;
    tonFb        : TON;
    tonTransport : TON;
    tonSettle    : TON;
    tonRelease   : TON;
    tonRobot     : TON;
    tonHorn      : TON;
    tpHorn       : TP;
    rtPbStart    : R_TRIG;
    rtPbReset    : R_TRIG;
    rtPePick     : R_TRIG;
    rtNewAlarm   : R_TRIG;
    rtRbToBin    : R_TRIG;
    RecoverHeld  : BOOL := FALSE;
    wdIo         : FB_Watchdog;
    wdRobot      : FB_Watchdog;
    w            : WORD;
    (* EtherNet/IP drive link *)
    wdEipScan    : FB_Watchdog;
    wdEipDrive   : FB_Watchdog;
    tpEipReset   : TP;
    EipLost      : BOOL;
    EipReady     : BOOL;
    Active       : BOOL;
  END_VAR

  (* ================================================== 1. inputs, clocks *)
  tonTick(IN := NOT tonTick.Q, PT := T#100ms);
  IF tonTick.Q THEN
    H_Heartbeat := (H_Heartbeat + 1) MOD 30000;
  END_IF;
  (* millisecond clock for cycle timing (saturates after 24 h) *)
  tonClock(IN := TRUE, PT := T#24h);
  (* matiec's TIME_TO_DINT yields whole seconds, so scale the TIME first *)
  NowMs := TIME_TO_DINT(tonClock.ET * 1000);

  rtPbStart(CLK := I_PbStart);
  rtPbReset(CLK := I_PbReset);
  rtPePick(CLK := I_PePick);
  rtRbToBin(CLK := I_RbStep >= 40 AND I_RbStep < 99);
  wdIo(Value := I_IoHeartbeat, Timeout := T#1s);
  wdRobot(Value := I_RbHeartbeat, Timeout := T#1s);
  (* EtherNet/IP drive link: the scanner reports the I/O connection running,
     and both the scanner heartbeat and the drive's own update counter move *)
  wdEipScan(Value := H_EipScanHb, Timeout := T#500ms);
  wdEipDrive(Value := H_EipDriveCnt, Timeout := T#500ms);
  EipLost := H_EipConn <> 1 OR wdEipScan.Lost OR wdEipDrive.Lost;
  EipReady := NOT EipLost AND (H_EipStatus AND WORD#1) <> WORD#0;

  (* ================================================== 2. commands, recipe *)
  CmdStart := (H_Cmd AND WORD#1) <> WORD#0 OR rtPbStart.Q;
  CmdStop  := (H_Cmd AND WORD#2) <> WORD#0 OR NOT I_PbStop;
  CmdReset := (H_Cmd AND WORD#4) <> WORD#0 OR rtPbReset.Q;
  CmdClearTrack := (H_Cmd AND WORD#8) <> WORD#0;
  H_Cmd := WORD#0;
  (* operator confirms the belt was emptied by hand: forget tracked parts;
     a part still at the pick eye is found and inspected again on start *)
  IF CmdClearTrack AND NOT (State = 1 OR State = 2 OR State = 3) THEN
    PartOnBelt := FALSE;
    PartAtPick := FALSE;
  END_IF;

  IF H_RcpReq = 1 THEN
    H_RcpReq := 0;
    SumD := INT_TO_DINT(H_RcpId) + INT_TO_DINT(H_RcpSpeed) + INT_TO_DINT(H_RcpQty)
          + INT_TO_DINT(H_RcpPickTo) + INT_TO_DINT(H_RcpRejectBad) + INT_TO_DINT(H_RcpWo);
    Chk := DINT_TO_WORD(SumD) XOR WORD#16#A5A5;
    IF NOT (State = 0 OR State = 4) THEN
      H_RecipeStatus := 4;                       (* not idle *)
    ELSIF Chk <> H_RcpChecksum THEN
      H_RecipeStatus := 3;                       (* checksum *)
    ELSIF H_RcpSpeed < 100 OR H_RcpSpeed > 600
       OR H_RcpQty < 1 OR H_RcpQty > 10000
       OR H_RcpPickTo < 50 OR H_RcpPickTo > 600
       OR H_RcpRejectBad < 0 OR H_RcpRejectBad > 1 THEN
      H_RecipeStatus := 2;                       (* range *)
    ELSE
      H_RecipeStatus := 1;
      RecipeOk := TRUE;
      RcpSpeed := H_RcpSpeed;
      RcpQty := H_RcpQty;
      (* matiec's DINT_TO_TIME takes whole seconds; the recipe is in 0.1 s *)
      RcpPickTo := DINT_TO_TIME(INT_TO_DINT(H_RcpPickTo)) / 10;
      RcpRejectBad := H_RcpRejectBad = 1;
      H_RecipeActive := H_RcpId;
      H_WoActive := H_RcpWo;
      H_TargetQty := H_RcpQty;
      H_Good := 0;
      H_Scrap := 0;
      H_Picks := 0;
      H_LastCycleMs := 0;
      IF State = 4 THEN
        State := 0;
      END_IF;
    END_IF;
  END_IF;

  (* ================================================== 3. alarms *)
  RobotInPickZone := I_RbStatus = 2 AND I_RbStep >= 10 AND I_RbStep <= 30;
  tonFb(IN := Q_M1Run AND NOT I_M1RunFb, PT := T#1s);
  tonTransport(IN := CvStep = 20 AND Q_M1Run, PT := T#10s);
  tonRobot(IN := RbSeq = 20 OR RbSeq = 52, PT := RcpPickTo);

  AlmCond := WORD#0;
  AlmCond := F_SetBit(AlmCond, 0, NOT I_EStopOk);
  AlmCond := F_SetBit(AlmCond, 1, NOT I_GuardClosed AND (State = 1 OR State = 2 OR State = 3));
  AlmCond := F_SetBit(AlmCond, 2, NOT I_M1OlOk);
  AlmCond := F_SetBit(AlmCond, 3, tonFb.Q);
  AlmCond := F_SetBit(AlmCond, 4, tonTransport.Q);
  AlmCond := F_SetBit(AlmCond, 5, tonRobot.Q);
  AlmCond := F_SetBit(AlmCond, 6, wdRobot.Lost);
  (* abort reported for the command in progress (ack = our seq), not a
     stale abort status from before a recovery command was issued *)
  AlmCond := F_SetBit(AlmCond, 7, I_RbStatus = 4 AND I_RbAckSeq = CmdSeq AND (RbSeq = 20 OR RbSeq = 52));
  AlmCond := F_SetBit(AlmCond, 11, wdIo.Lost);
  (* drive link lost while the cell is active trips; once latched the
     condition holds until the link is back, so reset cannot clear it early *)
  Active := State = 1 OR State = 2 OR State = 3;
  AlmCond := F_SetBit(AlmCond, 12, EipLost AND (Active OR F_GetBit(AlmLatched, 12)));
  (* PICK_FAILED (bit 10) is raised by the robot sequence *)

  AlmWarn := WORD#0;
  AlmWarn := F_SetBit(AlmWarn, 8, H_RecipeStatus >= 2);
  AlmWarn := F_SetBit(AlmWarn, 9, NOT I_FeederAvail AND CvStep = 10 AND (State = 2));
  AlmWarn := F_SetBit(AlmWarn, 12, EipLost AND NOT Active);

  (* no trips until the remote I/O has been polled for a while after start *)
  tonBoot(IN := TRUE, PT := T#3s);
  IF NOT tonBoot.Q THEN
    AlmCond := WORD#0;
  END_IF;
  AlmLatched := AlmLatched OR (AlmCond AND TripMask);
  IF CmdReset THEN
    (* reset clears only trips whose condition is gone *)
    AlmLatched := AlmLatched AND AlmCond;
  END_IF;
  H_AlarmsLatched := AlmLatched;
  H_Alarms := AlmLatched OR AlmCond OR AlmWarn;
  rtNewAlarm(CLK := (AlmLatched AND NOT PrevLatched) <> WORD#0);
  PrevLatched := AlmLatched;
  tpHorn(IN := rtNewAlarm.Q, PT := T#2s);

  (* ================================================== 4. cell state machine *)
  StartPermissive := RecipeOk AND I_EStopOk AND I_GuardClosed AND I_M1OlOk AND EipReady
                     AND AlmLatched = WORD#0 AND H_Good + H_Scrap < RcpQty;

  IF F_GetBit(AlmLatched, 0) THEN
    State := 6;                                       (* ESTOP   *)
  ELSIF AlmLatched <> WORD#0 THEN
    State := 5;                                       (* FAULTED *)
  END_IF;

  CASE State OF
    0: (* IDLE *)
      CvStep := 0;
      RbSeq := 0;
      StopReq := FALSE;
      (* resynchronise the handshake after a PLC or robot program restart *)
      IF (I_RbStatus = 1 OR I_RbStatus = 3) AND I_RbAckSeq <> CmdSeq THEN
        CmdSeq := I_RbAckSeq;
      END_IF;
      IF CmdStart AND StartPermissive THEN
        State := 1;
        (* recover first if the robot was stopped mid-cycle *)
        IF I_RbStatus = 4 OR I_RbGripper THEN
          RbSeq := 50;
        ELSE
          RbSeq := 10;
        END_IF;
      END_IF;
    1: (* STARTING - wait for robot recovery, then run *)
      IF RbSeq = 10 THEN
        State := 2;
        CvStep := 10;
      END_IF;
    2: (* RUNNING *)
      IF CmdStop THEN
        StopReq := TRUE;
        State := 3;
      ELSIF H_Good + H_Scrap >= RcpQty AND RbSeq = 10 THEN
        State := 4;
      END_IF;
    3: (* STOPPING - finish the part in transport and the robot cycle *)
      IF (CvStep = 10 OR CvStep = 40) AND RbSeq = 10 THEN
        State := 0;
      END_IF;
    4: (* COMPLETE - until the next recipe download *)
      CvStep := 0;
      RbSeq := 0;
    5, 6: (* FAULTED / ESTOP - sequences halted, part tracking kept *)
      CvStep := 0;
      RbSeq := 0;
      IF AlmLatched = WORD#0 THEN
        State := 0;
      END_IF;
  END_CASE;

  (* ================================================== 5. conveyor sequence *)
  InProcess := H_Good + H_Scrap;
  IF PartOnBelt OR PartAtPick THEN
    InProcess := InProcess + 1;
  END_IF;
  IF RbSeq = 20 THEN
    InProcess := InProcess + 1;
  END_IF;

  CASE CvStep OF
    10: (* need a part at the pick position *)
      IF PartAtPick THEN
        CvStep := 40;
      ELSIF I_PePick THEN
        CvStep := 30;                                 (* part found at pick *)
      ELSIF PartOnBelt THEN
        CvStep := 20;                                 (* resume transport   *)
      ELSIF NOT StopReq AND InProcess < RcpQty AND I_FeederAvail AND NOT I_PeEntry THEN
        PartOnBelt := TRUE;
        BeltRelMs := NowMs;
        CvStep := 15;
      END_IF;
    15: (* feeder release pulse *)
      tonRelease(IN := TRUE, PT := T#200ms);
      IF tonRelease.Q THEN
        tonRelease(IN := FALSE);
        CvStep := 20;
      END_IF;
    20: (* transport to the pick photo-eye *)
      IF I_PePick THEN
        CvStep := 30;
      END_IF;
    30: (* belt stopped: settle, then latch the inspection result *)
      tonSettle(IN := TRUE, PT := T#150ms);
      IF tonSettle.Q THEN
        tonSettle(IN := FALSE);
        PartGood := I_VisionOk;
        PartAtPick := TRUE;
        PickRelMs := BeltRelMs;
        PartOnBelt := FALSE;
        CvStep := 40;
      END_IF;
    40: (* part waiting for the robot; next part only once the eye is clear *)
      IF NOT PartAtPick AND NOT I_PePick THEN
        CvStep := 10;
      END_IF;
  END_CASE;

  (* ================================================== 6. robot sequence *)
  RobotReady := (I_RbStatus = 1 OR I_RbStatus = 3) AND I_RbAckSeq = CmdSeq
                AND Q_RbPermit = 1 AND NOT wdRobot.Lost;
  CASE RbSeq OF
    10: (* wait for a part at pick and a ready robot *)
      IF CvStep = 40 AND PartAtPick AND RobotReady THEN
        CmdSeq := (CmdSeq MOD 30000) + 1;
        IF PartGood OR NOT RcpRejectBad THEN
          CmdCode := 1;
        ELSE
          CmdCode := 2;
        END_IF;
        RbRelMs := PickRelMs;
        PartAtPick := FALSE;                          (* handed to the robot *)
        H_Picks := H_Picks + 1;
        RbSeq := 20;
      END_IF;
    20: (* wait for the robot to finish *)
      (* robot left the pick zone towards the bin but the part is still at
         the eye (the conveyor cannot have brought a new one: CvStep = 40) *)
      IF rtRbToBin.Q AND I_PePick AND CvStep = 40 THEN
        AlmLatched := F_SetBit(AlmLatched, 10, TRUE);
      END_IF;
      IF I_RbAckSeq = CmdSeq AND I_RbStatus = 3 THEN
        IF CmdCode = 1 THEN
          H_Good := H_Good + 1;
        ELSE
          H_Scrap := H_Scrap + 1;
        END_IF;
        CycleMs := NowMs - RbRelMs;
        IF CycleMs > 32767 THEN
          CycleMs := 32767;
        END_IF;
        H_LastCycleMs := DINT_TO_INT(CycleMs);
        RbSeq := 10;
      END_IF;
    50: (* recovery: robot drops a held part into the reject bin and homes *)
      IF (I_RbStatus = 1 OR I_RbStatus = 3 OR I_RbStatus = 4) AND Q_RbPermit = 1 THEN
        CmdSeq := (CmdSeq MOD 30000) + 1;
        CmdCode := 3;
        RecoverHeld := I_RbGripper;
        RbSeq := 52;
      END_IF;
    52:
      IF I_RbAckSeq = CmdSeq AND I_RbStatus = 3 THEN
        IF RecoverHeld THEN
          H_Scrap := H_Scrap + 1;                      (* held part scrapped *)
        END_IF;
        RbSeq := 10;
      END_IF;
  END_CASE;

  (* ================================================== 7. outputs *)
  Q_M1Run := (State = 2 OR State = 3) AND CvStep = 20 AND NOT I_PePick
             AND NOT RobotInPickZone AND I_EStopOk AND I_GuardClosed AND I_M1OlOk
             AND EipReady AND AlmLatched = WORD#0;
  Q_FeederRel := CvStep = 15;
  Q_M1SpeedSp := RcpSpeed;
  Q_Spare1 := 0;

  (* drive command over EtherNet/IP: run follows the hardwired enable, a reset
     command sends a 500 ms fault-reset pulse, speed reference from the recipe *)
  tpEipReset(IN := CmdReset, PT := T#500ms);
  w := WORD#0;
  w := F_SetBit(w, 0, Q_M1Run);
  w := F_SetBit(w, 1, tpEipReset.Q);
  H_EipCtl := w;
  H_EipSpeedRef := RcpSpeed;

  IF I_EStopOk AND I_GuardClosed AND NOT F_GetBit(AlmLatched, 0) AND NOT F_GetBit(AlmLatched, 1) THEN
    Q_RbPermit := 1;
  ELSE
    Q_RbPermit := 0;
  END_IF;
  Q_RbCmdSeq := CmdSeq;
  Q_RbCmdCode := CmdCode;

  Q_LampGreen := State = 2 OR State = 3;
  Q_LampAmber := State = 0 OR State = 1 OR State = 4 OR AlmWarn <> WORD#0;
  Q_LampRed := State = 5 OR State = 6;
  Q_Horn := tpHorn.Q;

  (* status words *)
  H_State := State;
  IF State = 2 OR State = 3 THEN
    H_Step := CvStep * 100 + RbSeq;
  ELSE
    H_Step := RbSeq;
  END_IF;
  H_RbStatus := I_RbStatus;
  H_RbStep := I_RbStep;
  H_Speed := I_M1Speed;

  w := WORD#0;
  w := F_SetBit(w, 0, I_EStopOk);
  w := F_SetBit(w, 1, I_GuardClosed);
  w := F_SetBit(w, 2, I_M1RunFb);
  w := F_SetBit(w, 3, I_PeEntry);
  w := F_SetBit(w, 4, I_PePick);
  w := F_SetBit(w, 5, I_VisionOk);
  w := F_SetBit(w, 6, I_PbStart);
  w := F_SetBit(w, 7, I_PbStop);
  w := F_SetBit(w, 8, I_PbReset);
  w := F_SetBit(w, 9, I_M1OlOk);
  w := F_SetBit(w, 10, I_FeederAvail);
  H_DiImage := w;
  w := WORD#0;
  w := F_SetBit(w, 0, Q_M1Run);
  w := F_SetBit(w, 1, Q_FeederRel);
  w := F_SetBit(w, 2, Q_LampGreen);
  w := F_SetBit(w, 3, Q_LampAmber);
  w := F_SetBit(w, 4, Q_LampRed);
  w := F_SetBit(w, 5, Q_Horn);
  H_DoImage := w;

  (* SCADA summary (DNP3 outstation points) *)
  Q_ScRunning := State = 2 OR State = 3;
  Q_ScFaulted := State = 5;
  Q_ScEstop := State = 6;
  Q_ScRobotBusy := I_RbStatus = 2;
  Q_ScComplete := State = 4;
  Q_ScAlarmLatched := AlmLatched <> WORD#0;
  Q_ScState := State;
  Q_ScGood := H_Good;
  Q_ScScrap := H_Scrap;
  Q_ScCycleMs := H_LastCycleMs;
  Q_ScAlarms := WORD_TO_INT(H_Alarms);
  Q_ScRecipe := H_RecipeActive;
  Q_ScWo := H_WoActive;
  Q_ScHeartbeat := H_Heartbeat;
END_PROGRAM
