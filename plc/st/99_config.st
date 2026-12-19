(* ==========================================================================
   File    : 99_config.st
   Content : configuration - one resource, one cyclic task at 10 ms
   ========================================================================== *)
CONFIGURATION Config0
  RESOURCE Res0 ON PLC
    TASK MainTask(INTERVAL := T#10ms, PRIORITY := 0);
    PROGRAM PickCell WITH MainTask : PRG_PickCell;
  END_RESOURCE
END_CONFIGURATION
