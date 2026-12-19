/* ==========================================================================
   Conveyor drive M1 as an EtherNet/IP adapter (target), application layer
   for the OpENer stack (POSIX port). Built into the OpENer tree in place of
   its sample application, see enip/Dockerfile.

   Assemblies (little endian, CIP byte order):
     100  T->O  drive status, 12 bytes      (input assembly, produced)
            UINT status word   bit0 READY, bit1 RUNNING, bit2 AT_REF,
                               bit3 FAULT, bit4 I/O CONNECTED (run mode)
            INT  actual speed, mm/s
            UINT status update counter (+1 per produced T->O packet)
            UINT echo of the PLC heartbeat last received in O->T
            UINT fault code    0 none, 1 I/O connection timed out
            UINT O->T packets received (mod 65536)
     150  O->T  drive command, 8 bytes      (output assembly, consumed)
            UINT control word  bit0 RUN, bit1 FAULT_RESET (rising edge)
            INT  speed reference, mm/s (clamped 0..max speed)
            UINT PLC heartbeat
            UINT reserved
     151  configuration, 4 bytes: UINT accel (10 mm/s^2), UINT max speed mm/s
     152  heartbeat assembly for input-only connections (0 bytes)
     153  heartbeat assembly for listen-only connections (0 bytes)

   Drive model: the actual speed ramps towards the reference at the configured
   acceleration while RUN is set, the I/O connection is in run mode and there
   is no fault. If the exclusive-owner connection times out the drive latches
   fault 1 (communication loss) and ramps to zero; a FAULT_RESET edge on a new
   connection clears it.

   Simulation coupling (not part of the control network): every 5 ms the
   drive sends its actual speed to the plant simulator over UDP
   (SHAFT_HOST:SHAFT_PORT), standing in for the motor shaft that moves the
   belt.

   Vendor-specific class 0x64 "simulation test hooks", instance 1:
     attr 1 UINT  freeze_ms   (get/set) the adapter stops servicing the
                              network for this many ms, once (fault injection
                              for the FAT: a hung device)
     attr 2 UDINT O->T packets received (get)
     attr 3 UDINT T->O packets produced (get)

   Explicit Set_Attribute_Single on assembly data (attribute 3) is refused:
   only the I/O connection writes the drive command.
   ========================================================================== */

#include <arpa/inet.h>
#include <netdb.h>
#include <netinet/in.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include "appcontype.h"
#include "cipcommon.h"
#include "cipidentity.h"
#include "cipqos.h"
#include "ciptcpipinterface.h"
#include "nvdata.h"
#include "opener_api.h"
#include "trace.h"

#define ASM_STATUS 100
#define ASM_COMMAND 150
#define ASM_CONFIG 151
#define ASM_HB_INPUT_ONLY 152
#define ASM_HB_LISTEN_ONLY 153
#define ASM_STATUS_SIZE 12
#define ASM_COMMAND_SIZE 8
#define ASM_CONFIG_SIZE 4
#define SIM_CLASS_CODE 0x64

#define ST_READY 0x0001
#define ST_RUNNING 0x0002
#define ST_AT_REF 0x0004
#define ST_FAULT 0x0008
#define ST_CONNECTED 0x0010
#define CW_RUN 0x0001
#define CW_FAULT_RESET 0x0002
#define FAULT_COMM_LOSS 1

#define SHAFT_PERIOD_MS 5.0

/* run/idle header of the last consumed O->T packet, kept by the stack
   (cipioconnection.c); RunIdleChanged() only fires on a change of it */
extern EipUint32 g_run_idle_state;

EipUint8 g_status[ASM_STATUS_SIZE];   /* T->O */
EipUint8 g_command[ASM_COMMAND_SIZE]; /* O->T */
EipUint8 g_config[ASM_CONFIG_SIZE];

/* drive state */
static double s_actual = 0.0;       /* mm/s */
static int s_ref = 0;               /* mm/s */
static bool s_run_cmd = false;
static bool s_reset_prev = false;
static bool s_connected = false;    /* exclusive owner connection open */
static bool s_run_mode = false;     /* run/idle header of the last O->T packet: run */
static EipUint16 s_fault = 0;
static EipUint16 s_plc_hb = 0;
static EipUint16 s_update_counter = 0;
static double s_accel = 10000.0;    /* mm/s^2 */
static int s_max_speed = 1000;      /* mm/s */
static double s_last_t = -1.0;

/* test hooks (class 0x64) */
static CipUint g_freeze_ms = 0;
static CipUdint g_rx_count = 0;
static CipUdint g_tx_count = 0;

/* motor shaft coupling to the plant simulator */
static int s_shaft_fd = -1;
static struct sockaddr_in s_shaft_addr;
static bool s_shaft_ok = false;
static double s_shaft_next = 0.0;
static double s_shaft_retry = 0.0;
static EipUint32 s_shaft_seq = 0;

static double now_s(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (double) ts.tv_sec + (double) ts.tv_nsec * 1e-9;
}

static void put_u16(EipUint8 *b, int off, EipUint16 v) {
  b[off] = (EipUint8) (v & 0xFF);
  b[off + 1] = (EipUint8) (v >> 8);
}

static EipUint16 get_u16(const EipUint8 *b, int off) {
  return (EipUint16) (b[off] | (b[off + 1] << 8));
}

static void shaft_resolve(void) {
  const char *host = getenv("SHAFT_HOST");
  const char *port = getenv("SHAFT_PORT");
  if (host == NULL || port == NULL || *host == '\0') {
    return;
  }
  struct addrinfo hints, *res = NULL;
  memset(&hints, 0, sizeof(hints));
  hints.ai_family = AF_INET;
  hints.ai_socktype = SOCK_DGRAM;
  if (getaddrinfo(host, port, &hints, &res) == 0 && res != NULL) {
    memcpy(&s_shaft_addr, res->ai_addr, sizeof(s_shaft_addr));
    freeaddrinfo(res);
    if (s_shaft_fd < 0) {
      s_shaft_fd = socket(AF_INET, SOCK_DGRAM, 0);
    }
    s_shaft_ok = s_shaft_fd >= 0;
    if (s_shaft_ok) {
      printf("drive: shaft coupling to %s:%s\n", host, port);
      fflush(stdout);
    }
  }
}

static void shaft_send(double t) {
  if (!s_shaft_ok) {
    if (t >= s_shaft_retry) {
      s_shaft_retry = t + 1.0;
      shaft_resolve();
    }
    return;
  }
  if (t < s_shaft_next) {
    return;
  }
  s_shaft_next = t + SHAFT_PERIOD_MS / 1000.0;
  /* "SHFT", u32 sequence, f32 actual speed mm/s, u16 status word (LE) */
  EipUint8 msg[14];
  float speed = (float) s_actual;
  EipUint16 status = get_u16(g_status, 0);
  memcpy(msg, "SHFT", 4);
  s_shaft_seq++;
  msg[4] = (EipUint8) (s_shaft_seq & 0xFF);
  msg[5] = (EipUint8) ((s_shaft_seq >> 8) & 0xFF);
  msg[6] = (EipUint8) ((s_shaft_seq >> 16) & 0xFF);
  msg[7] = (EipUint8) ((s_shaft_seq >> 24) & 0xFF);
  memcpy(&msg[8], &speed, 4); /* x86-64 and aarch64 are little endian */
  put_u16(msg, 12, status);
  (void) sendto(s_shaft_fd, msg, sizeof(msg), 0, (struct sockaddr *) &s_shaft_addr,
                sizeof(s_shaft_addr));
}

static EipUint16 status_word(void) {
  EipUint16 w = 0;
  s_run_mode = (g_run_idle_state & 0x0001) != 0;
  if (s_fault == 0) {
    w |= ST_READY;
  }
  if (s_actual > 0.5) {
    w |= ST_RUNNING;
  }
  if (s_run_cmd && s_fault == 0 && s_actual > 0.5 && abs((int) (s_actual + 0.5) - s_ref) <= 5) {
    w |= ST_AT_REF;
  }
  if (s_fault != 0) {
    w |= ST_FAULT;
  }
  if (s_connected && s_run_mode) {
    w |= ST_CONNECTED;
  }
  return w;
}

static void update_status(void) {
  put_u16(g_status, 0, status_word());
  put_u16(g_status, 2, (EipUint16) (EipInt16) (s_actual + 0.5));
  put_u16(g_status, 4, s_update_counter);
  put_u16(g_status, 6, s_plc_hb);
  put_u16(g_status, 8, s_fault);
  put_u16(g_status, 10, (EipUint16) (g_rx_count & 0xFFFF));
}

static EipStatus CreateSimHooksClass(void) {
  CipClass *cls = CreateCipClass(SIM_CLASS_CODE, 7, 7, 2, 3, 3, 2, 1,
                                 "Simulation test hooks", 1, NULL);
  if (cls == NULL) {
    return kEipStatusError;
  }
  CipInstance *inst = GetCipInstance(cls, 1);
  InsertAttribute(inst, 1, kCipUint, EncodeCipUint,
                  (CipAttributeDecodeFromMessage) DecodeCipUint, &g_freeze_ms,
                  kGetableSingle | kSetable);
  InsertAttribute(inst, 2, kCipUdint, EncodeCipUdint, NULL, &g_rx_count, kGetableSingle);
  InsertAttribute(inst, 3, kCipUdint, EncodeCipUdint, NULL, &g_tx_count, kGetableSingle);
  InsertService(cls, kGetAttributeSingle, &GetAttributeSingle, "GetAttributeSingle");
  InsertService(cls, kSetAttributeSingle, &SetAttributeSingle, "SetAttributeSingle");
  return kEipStatusOk;
}

/* ------------------------------------------------ called by the stack */
EipStatus ApplicationInitialization(void) {
  memset(g_status, 0, sizeof(g_status));
  memset(g_command, 0, sizeof(g_command));
  put_u16(g_config, 0, (EipUint16) (s_accel / 10.0));
  put_u16(g_config, 2, (EipUint16) s_max_speed);
  update_status();

  CreateAssemblyObject(ASM_STATUS, g_status, sizeof(g_status));
  CreateAssemblyObject(ASM_COMMAND, g_command, sizeof(g_command));
  CreateAssemblyObject(ASM_CONFIG, g_config, sizeof(g_config));
  CreateAssemblyObject(ASM_HB_INPUT_ONLY, NULL, 0);
  CreateAssemblyObject(ASM_HB_LISTEN_ONLY, NULL, 0);

  /* assembly data is written only by the I/O connection (and the Forward
     Open configuration data): Set_Attribute_Single on attribute 3 of the
     assembly class is refused with 0x0E (attribute not settable), so an
     explicit client cannot drive the motor. OpENer keeps settability per
     class and attribute number, so this applies to every assembly. */
  CipClass *asm_class = GetCipClass(0x04);
  if (asm_class != NULL) {
    asm_class->set_bit_mask[3 / 8] &= (EipUint8) ~(1U << (3 % 8));
  }

  ConfigureExclusiveOwnerConnectionPoint(0, ASM_COMMAND, ASM_STATUS, ASM_CONFIG);
  ConfigureInputOnlyConnectionPoint(0, ASM_HB_INPUT_ONLY, ASM_STATUS, ASM_CONFIG);
  ConfigureListenOnlyConnectionPoint(0, ASM_HB_LISTEN_ONLY, ASM_STATUS, ASM_CONFIG);

  InsertGetSetCallback(GetCipClass(kCipQoSClassCode), NvQosSetCallback, kNvDataFunc);
  InsertGetSetCallback(GetCipClass(kCipTcpIpInterfaceClassCode), NvTcpipSetCallback, kNvDataFunc);

  if (CreateSimHooksClass() != kEipStatusOk) {
    return kEipStatusError;
  }
  shaft_resolve();
  printf("drive: assemblies T->O %d (%d B), O->T %d (%d B), config %d (%d B)\n", ASM_STATUS,
         ASM_STATUS_SIZE, ASM_COMMAND, ASM_COMMAND_SIZE, ASM_CONFIG, ASM_CONFIG_SIZE);
  fflush(stdout);
  return kEipStatusOk;
}

/* called from ManageConnections() once per timer tick */
void HandleApplication(void) {
  if (g_freeze_ms > 0) {
    /* simulated hang: nothing is produced, consumed or answered */
    unsigned int ms = g_freeze_ms;
    g_freeze_ms = 0;
    printf("drive: freezing for %u ms (test hook)\n", ms);
    fflush(stdout);
    usleep(ms * 1000U);
  }
  double t = now_s();
  if (s_last_t < 0.0) {
    s_last_t = t;
  }
  double dt = t - s_last_t;
  s_last_t = t;
  if (dt > 0.5) {
    dt = 0.5;
  }
  s_run_mode = (g_run_idle_state & 0x0001) != 0;
  double target = 0.0;
  if (s_run_cmd && s_connected && s_run_mode && s_fault == 0) {
    target = (double) s_ref;
  }
  double step = s_accel * dt;
  if (s_actual < target) {
    s_actual = (s_actual + step > target) ? target : s_actual + step;
  } else if (s_actual > target) {
    s_actual = (s_actual - step < target) ? target : s_actual - step;
  }
  update_status();
  shaft_send(t);
}

void CheckIoConnectionEvent(unsigned int output_assembly_id, unsigned int input_assembly_id,
                            IoConnectionEvent io_connection_event) {
  if (output_assembly_id != ASM_COMMAND) {
    return; /* input-only / listen-only connections do not own the drive */
  }
  (void) input_assembly_id;
  switch (io_connection_event) {
    case kIoConnectionEventOpened:
      s_connected = true;
      printf("drive: exclusive owner connection opened\n");
      break;
    case kIoConnectionEventTimedOut:
      s_connected = false;
      s_fault = FAULT_COMM_LOSS;
      printf("drive: I/O connection timed out -> fault %d, ramp to stop\n", FAULT_COMM_LOSS);
      break;
    case kIoConnectionEventClosed:
      s_connected = false;
      printf("drive: I/O connection closed -> ramp to stop\n");
      break;
    default:
      break;
  }
  fflush(stdout);
  update_status();
}

EipStatus AfterAssemblyDataReceived(CipInstance *instance) {
  switch (instance->instance_number) {
    case ASM_COMMAND: {
      EipUint16 cw = get_u16(g_command, 0);
      int ref = (int) (EipInt16) get_u16(g_command, 2);
      if (ref < 0) {
        ref = 0;
      }
      if (ref > s_max_speed) {
        ref = s_max_speed;
      }
      s_ref = ref;
      s_run_cmd = (cw & CW_RUN) != 0;
      bool reset = (cw & CW_FAULT_RESET) != 0;
      if (reset && !s_reset_prev && s_fault != 0) {
        printf("drive: fault %u reset\n", s_fault);
        fflush(stdout);
        s_fault = 0;
      }
      s_reset_prev = reset;
      s_plc_hb = get_u16(g_command, 4);
      g_rx_count++;
      return kEipStatusOk;
    }
    case ASM_CONFIG: {
      EipUint16 accel = get_u16(g_config, 0);
      EipUint16 vmax = get_u16(g_config, 2);
      if (accel == 0 || vmax == 0 || vmax > 2000) {
        return kEipStatusError; /* configuration rejected */
      }
      s_accel = accel * 10.0;
      s_max_speed = vmax;
      return kEipStatusOk;
    }
    default:
      return kEipStatusOk;
  }
}

EipBool8 BeforeAssemblyDataSend(CipInstance *instance) {
  if (instance->instance_number == ASM_STATUS) {
    s_update_counter++;
    g_tx_count++;
    update_status();
  }
  return true;
}

EipStatus ResetDevice(void) {
  CloseAllConnections();
  CipQosUpdateUsedSetQosValues();
  return kEipStatusOk;
}

EipStatus ResetDeviceToInitialConfiguration(void) {
  g_tcpip.encapsulation_inactivity_timeout = 120;
  CipQosResetAttributesToDefaultValues();
  ResetDevice();
  return kEipStatusOk;
}

void *CipCalloc(size_t number_of_elements, size_t size_of_element) {
  return calloc(number_of_elements, size_of_element);
}

void CipFree(void *data) {
  free(data);
}

void RunIdleChanged(EipUint32 run_idle_value) {
  if ((run_idle_value & 0x0001) != 0) {
    CipIdentitySetExtendedDeviceStatus(kAtLeastOneIoConnectionInRunMode);
  } else {
    CipIdentitySetExtendedDeviceStatus(kAtLeastOneIoConnectionEstablishedAllInIdleMode);
  }
  printf("drive: run/idle -> %s\n", (run_idle_value & 0x0001) ? "run" : "idle");
  fflush(stdout);
}
