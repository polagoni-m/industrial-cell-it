"""Secure OPC UA client helper (Basic256Sha256 SignAndEncrypt + user token).

Used by the historian logger, MES and the FAT harness. The server
certificate is pinned (loaded from the PKI volume, not fetched unverified).
"""

from __future__ import annotations

import os
from pathlib import Path

from asyncua import Client, ua
from asyncua.crypto.security_policies import SecurityPolicyBasic256Sha256

from cell.opcua.server import NS_URI
from cell.security.pki import client_uri


def make_client(url: str, pki: Path, name: str, user: str | None = None, password: str | None = None,
                timeout: float = 4.0) -> Client:
    c = Client(url, timeout=timeout)
    c.application_uri = client_uri(name)
    c.set_user(user if user is not None else os.environ.get("OPCUA_USER", "operator"))
    c.set_password(password if password is not None else os.environ.get("OPCUA_PASSWORD", "change-me-demo-only"))
    c._icit_security = (  # applied in connect_secure (set_security is async)
        str(pki / name / "cert.der"), str(pki / name / "key.pem"), str(pki / "server" / "cert.der"))
    return c


async def connect_secure(c: Client) -> Client:
    cert, key, server_cert = c._icit_security
    await c.set_security(SecurityPolicyBasic256Sha256, cert, key, server_certificate=server_cert,
                         mode=ua.MessageSecurityMode.SignAndEncrypt)
    await c.connect()
    return c


async def tag_nodes(c: Client, paths: list[str]) -> dict[str, object]:
    idx = await c.get_namespace_index(NS_URI)
    return {p: c.get_node(ua.NodeId(p, idx)) for p in paths}
