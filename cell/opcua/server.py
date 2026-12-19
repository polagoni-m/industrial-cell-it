"""OPC UA server for the cell (asyncua), control-zone side of the ops conduit.

Security:
  * one endpoint, SecurityPolicy Basic256Sha256 with SignAndEncrypt only
    (no "None" endpoint, so plaintext sessions are impossible);
  * client application certificates are pinned: only certificates in
    <pki>/trusted are accepted (BadCertificateUntrusted otherwise);
  * user token: username/password only (no anonymous), checked against
    OPCUA_USER / OPCUA_PASSWORD from the environment;
  * every variable is read-only (AccessLevel CurrentRead).

Address space (ISA-95 equipment hierarchy): Objects/Site/Area1/PickCell/
{PLC, Conveyor, Robot, Production}. Values come from the PLC's Modbus
server (%MW status block), polled every 100 ms.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import os
from pathlib import Path

from asyncua import Server, ua
from asyncua.common.utils import ServiceError
from asyncua.crypto.permission_rules import User, UserRole
from asyncua.server.user_managers import UserManager
from cryptography import x509

from cell import iomap
from cell.plcclient import PlcClient, PlcError
from cell.security.pki import SERVER_URI

log = logging.getLogger("opcua")
NS_URI = "urn:icit:pickcell"

# (browse name, data type, source) ; source = MW word, or (MW word, bit)
TAGS: dict[str, list[tuple[str, ua.VariantType, object]]] = {
    "PLC": [
        ("StateCode", ua.VariantType.Int16, iomap.MW_STATE),
        ("Step", ua.VariantType.Int16, iomap.MW_STEP),
        ("Heartbeat", ua.VariantType.Int16, iomap.MW_HEARTBEAT),
        ("Alarms", ua.VariantType.UInt16, iomap.MW_ALARMS),
        ("AlarmsLatched", ua.VariantType.UInt16, iomap.MW_ALARMS_LATCHED),
        ("RecipeActive", ua.VariantType.Int16, iomap.MW_RECIPE_ACTIVE),
        ("RecipeStatus", ua.VariantType.Int16, iomap.MW_RECIPE_STATUS),
        ("WorkOrder", ua.VariantType.Int16, iomap.MW_WO_ACTIVE),
        ("TargetQty", ua.VariantType.Int16, iomap.MW_TARGET_QTY),
    ],
    "Conveyor": [
        ("SpeedMmS", ua.VariantType.Int16, iomap.MW_SPEED),
        ("RunCmd", ua.VariantType.Boolean, (iomap.MW_DO_IMAGE, 0)),
        ("RunFeedback", ua.VariantType.Boolean, (iomap.MW_DI_IMAGE, 2)),
        ("PartAtEntry", ua.VariantType.Boolean, (iomap.MW_DI_IMAGE, 3)),
        ("PartAtPick", ua.VariantType.Boolean, (iomap.MW_DI_IMAGE, 4)),
        ("EStopOk", ua.VariantType.Boolean, (iomap.MW_DI_IMAGE, 0)),
        ("GuardClosed", ua.VariantType.Boolean, (iomap.MW_DI_IMAGE, 1)),
    ],
    "Robot": [
        ("Status", ua.VariantType.Int16, iomap.MW_RB_STATUS),
        ("Step", ua.VariantType.Int16, iomap.MW_RB_STEP),
    ],
    "Production": [
        ("Good", ua.VariantType.Int16, iomap.MW_GOOD),
        ("Scrap", ua.VariantType.Int16, iomap.MW_SCRAP),
        ("Picks", ua.VariantType.Int16, iomap.MW_PICKS),
        ("LastCycleMs", ua.VariantType.Int16, iomap.MW_LAST_CYCLE_MS),
    ],
}


def tag_paths() -> list[str]:
    return [f"{grp}.{name}" for grp, rows in TAGS.items() for name, _, _ in rows] + ["PLC.State", "PLC.AlarmText"]


def _s16(v: int) -> int:
    return v - 0x10000 if v >= 0x8000 else v


class EnvUserManager(UserManager):
    """Username/password from the environment; no anonymous access."""

    def __init__(self, user: str, password: str):
        self.user, self.password = user, password
        self.rejected = 0

    def get_user(self, iserver, username=None, password=None, certificate=None):
        if username is not None and password is not None \
                and hmac.compare_digest(username, self.user) and hmac.compare_digest(password, self.password):
            return User(role=UserRole.User, name=username)
        self.rejected += 1
        return None


class PinnedCertificates:
    """Certificate validator: accept only client certificates in the trusted dir."""

    def __init__(self, trusted_dir: Path):
        self.fingerprints: set[bytes] = set()
        for f in sorted(trusted_dir.glob("*.der")):
            cert = x509.load_der_x509_certificate(f.read_bytes())
            self.fingerprints.add(cert.fingerprint(cert.signature_hash_algorithm))
        self.rejected = 0

    async def __call__(self, cert: x509.Certificate, app_description: ua.ApplicationDescription) -> None:
        if cert.fingerprint(cert.signature_hash_algorithm) not in self.fingerprints:
            self.rejected += 1
            log.warning("rejected untrusted client certificate %s", cert.subject.rfc4514_string())
            raise ServiceError(ua.StatusCodes.BadCertificateUntrusted)


async def build_server(pki: Path, port: int, user: str, password: str) -> tuple[Server, dict]:
    server = Server(user_manager=EnvUserManager(user, password))
    await server.init()
    server.set_endpoint(f"opc.tcp://0.0.0.0:{port}/")
    server.set_server_name("industrial-cell-it pick cell")
    await server.set_application_uri(SERVER_URI)
    server.set_security_policy([ua.SecurityPolicyType.Basic256Sha256_SignAndEncrypt])
    server.set_identity_tokens([ua.UserNameIdentityToken])
    await server.load_certificate(str(pki / "server" / "cert.der"))
    await server.load_private_key(str(pki / "server" / "key.pem"))
    server.set_certificate_validator(PinnedCertificates(pki / "trusted"))

    idx = await server.register_namespace(NS_URI)
    site = await server.nodes.objects.add_object(idx, "Site")
    area = await site.add_object(idx, "Area1")
    cell = await area.add_object(idx, "PickCell")
    nodes: dict[str, tuple] = {}
    for grp, rows in TAGS.items():
        obj = await cell.add_object(idx, grp)
        for name, vtype, src in rows:
            init = False if vtype == ua.VariantType.Boolean else 0
            var = await obj.add_variable(ua.NodeId(f"{grp}.{name}", idx), name, ua.Variant(init, vtype))
            nodes[f"{grp}.{name}"] = (var, vtype, src)
        if grp == "PLC":
            st = await obj.add_variable(ua.NodeId("PLC.State", idx), "State", ua.Variant("", ua.VariantType.String))
            at = await obj.add_variable(ua.NodeId("PLC.AlarmText", idx), "AlarmText", ua.Variant("", ua.VariantType.String))
            nodes["PLC.State"] = (st, ua.VariantType.String, "state")
            nodes["PLC.AlarmText"] = (at, ua.VariantType.String, "alarms")
    return server, nodes


def decode(regs: list[int], vtype: ua.VariantType, src) -> object:
    if src == "state":
        return iomap.STATE_NAMES.get(regs[iomap.MW_STATE], "?")
    if src == "alarms":
        return ",".join(iomap.alarm_names(regs[iomap.MW_ALARMS]))
    if isinstance(src, tuple):
        return bool(regs[src[0]] >> src[1] & 1)
    v = regs[src]
    return v if vtype == ua.VariantType.UInt16 else _s16(v)


async def poll_plc(plc: PlcClient, nodes: dict, period: float) -> None:
    ok = False
    while True:
        try:
            regs = await asyncio.to_thread(plc.read_mw, 0, iomap.MW_STATUS_LEN)
            status = ua.StatusCode(ua.StatusCodes.Good)
            ok = True
        except PlcError:
            if ok:
                log.warning("PLC read failed; values marked BadCommunicationError")
            ok = False
            regs = None
            status = ua.StatusCode(ua.StatusCodes.BadCommunicationError)
        for var, vtype, src in nodes.values():
            if regs is None:
                dv = ua.DataValue(StatusCode=status)
            else:
                dv = ua.DataValue(ua.Variant(decode(regs, vtype, src), vtype), StatusCode=status)
            await var.write_value(dv)
        await asyncio.sleep(period)


async def amain(args: argparse.Namespace) -> None:
    user = os.environ.get("OPCUA_USER", "operator")
    password = os.environ.get("OPCUA_PASSWORD", "change-me-demo-only")
    server, nodes = await build_server(args.pki, args.port, user, password)
    plc = PlcClient(args.plc_host, args.plc_port)
    plc.connect(wait_s=30)
    async with server:
        log.info("OPC UA server on :%d, %d tags, Basic256Sha256 SignAndEncrypt only", args.port, len(nodes))
        await poll_plc(plc, nodes, args.period)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pki", type=Path, default=Path("/pki"))
    ap.add_argument("--port", type=int, default=4840)
    ap.add_argument("--plc-host", default="plc")
    ap.add_argument("--plc-port", type=int, default=502)
    ap.add_argument("--period", type=float, default=0.1)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("asyncua").setLevel(logging.WARNING)
    asyncio.run(amain(args))


if __name__ == "__main__":
    main()
