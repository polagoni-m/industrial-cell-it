(* ==========================================================================
   Project : industrial-cell-it  -  conveyor + 6-axis robot pick cell
   File    : 01_util.st
   Content : helper functions
   Target  : OpenPLC Runtime v3 (matiec IEC 61131-3 compiler)
   ========================================================================== *)

(* F_SetBit - return W with bit number Bit set to Val (status packing for
   the Modbus %MW interface; OpenPLC exposes words, not %MX bits). *)
FUNCTION F_SetBit : WORD
  VAR_INPUT
    W   : WORD;
    Bit : INT;
    Val : BOOL;
  END_VAR
  IF Val THEN
    F_SetBit := W OR SHL(WORD#1, Bit);
  ELSE
    F_SetBit := W AND NOT SHL(WORD#1, Bit);
  END_IF;
END_FUNCTION

(* F_GetBit - TRUE if bit number Bit of W is set. *)
FUNCTION F_GetBit : BOOL
  VAR_INPUT
    W   : WORD;
    Bit : INT;
  END_VAR
  F_GetBit := (SHR(W, Bit) AND WORD#1) <> WORD#0;
END_FUNCTION

(* FB_Watchdog - TRUE when the watched counter has not changed for Timeout.
   Used for the remote I/O node and robot program heartbeats. *)
FUNCTION_BLOCK FB_Watchdog
  VAR_INPUT
    Value   : INT;
    Timeout : TIME := T#1s;
  END_VAR
  VAR_OUTPUT
    Lost : BOOL;
  END_VAR
  VAR
    Last : INT;
    tonSame : TON;
  END_VAR
  tonSame(IN := Value = Last, PT := Timeout);
  Lost := tonSame.Q;
  IF Value <> Last THEN
    tonSame(IN := FALSE);
  END_IF;
  Last := Value;
END_FUNCTION_BLOCK
