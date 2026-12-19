"""Generate the OPC UA application certificates at runtime (never committed).

Creates self-signed RSA-2048 / SHA-256 application instance certificates:
  server/        opcua server  (serverAuth, URI urn:icit:opcua-server, SAN opcua)
  <client>/      historian, mes, fat  (clientAuth)
  trusted/       copies of the client certificates the server accepts
                 (certificate pinning: anything else is BadCertificateUntrusted)

Run by the one-shot `pki-init` service into a Docker volume. Existing valid
files are kept, so restarts do not rotate keys.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
from pathlib import Path

from asyncua.crypto.cert_gen import setup_self_signed_certificate
from cryptography.x509.oid import ExtendedKeyUsageOID

SERVER_URI = "urn:icit:opcua-server"
CLIENTS = ["historian", "mes", "fat"]


def client_uri(name: str) -> str:
    return f"urn:icit:{name}"


async def make(dirpath: Path, name: str, uri: str, host: str, server: bool) -> tuple[Path, Path]:
    d = dirpath / name
    d.mkdir(parents=True, exist_ok=True)
    key, cert = d / "key.pem", d / "cert.der"
    use = [ExtendedKeyUsageOID.SERVER_AUTH] if server else [ExtendedKeyUsageOID.CLIENT_AUTH]
    await setup_self_signed_certificate(
        key, cert, uri, host, use,
        {"countryName": "US", "organizationName": "industrial-cell-it demo", "commonName": name},
    )
    os.chmod(key, 0o600)
    return key, cert


async def run(dirpath: Path) -> None:
    await make(dirpath, "server", SERVER_URI, "opcua", server=True)
    trusted = dirpath / "trusted"
    trusted.mkdir(parents=True, exist_ok=True)
    for c in CLIENTS:
        _, cert = await make(dirpath, c, client_uri(c), c, server=False)
        shutil.copy(cert, trusted / f"{c}.der")
    print(f"pki: server + {len(CLIENTS)} client certificates in {dirpath}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", type=Path, default=Path("/pki"))
    asyncio.run(run(ap.parse_args().dir))


if __name__ == "__main__":
    main()
