# OpenPLC Runtime v3 (soft PLC) with the pick-cell ST program compiled in.
#
# Stage 1 builds OpenPLC v3 from its GitHub repo with the project's own
#         installer (matiec IEC 61131-3 compiler, glue generator, libmodbus, ...).
# Stage 2 concatenates the ST sources and compiles them exactly like the
#         OpenPLC web UI does (scripts/compile_program.sh -> iec2c -> g++).
# Stage 3 is a slim runtime image that only carries the PLC binary and the
#         six shared libraries it links against (libmodbus, snap7, OpenDNP3).
#
# Build context: the repository root (see docker-compose.yml).

ARG DEBIAN_TAG=trixie-slim

# ---------------------------------------------------------------- stage 1
FROM debian:${DEBIAN_TAG} AS openplc-base
ARG OPENPLC_REPO=https://github.com/thiagoralves/OpenPLC_v3.git
# Pinned so the build is reproducible (master as of 2026-04-04).
ARG OPENPLC_COMMIT=b5d41356dab4aeadca0dd7ca64ba542f870b595d

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*

RUN git init -q /openplc \
 && cd /openplc \
 && git remote add origin "${OPENPLC_REPO}" \
 && git fetch -q --depth 1 origin "${OPENPLC_COMMIT}" \
 && git checkout -q FETCH_HEAD

WORKDIR /openplc
# The upstream installer: apt deps, matiec, st_optimizer, glue_generator,
# OpenDNP3, libmodbus, snap7, then compiles the blank program once.
RUN MAKEFLAGS="-j$(nproc)" ./install.sh docker > /tmp/openplc_install.log 2>&1 \
 || (tail -n 80 /tmp/openplc_install.log; exit 1) \
 && rm -rf /var/lib/apt/lists/* \
 && test -x /openplc/webserver/iec2c

# ---------------------------------------------------------------- stage 2
FROM openplc-base AS program
# ST sources are concatenated in file-name order: function blocks first,
# then the main program, then the CONFIGURATION/RESOURCE/TASK.
COPY plc/st/ /tmp/st/
RUN cat /tmp/st/*.st > /openplc/webserver/st_files/pick_cell.st \
 && cd /openplc/webserver \
 && ./scripts/compile_program.sh pick_cell.st \
 && test -x core/openplc \
 && mkdir -p /out/lib \
 && cp core/openplc /out/openplc \
 && ldd core/openplc | awk '/=> \/(usr\/local\/lib|lib)\/lib(modbus|snap7|asiodnp3|asiopal|opendnp3|openpal)/ {print $3}' \
    | xargs -r -I{} cp -L {} /out/lib/ \
 && test "$(ls /out/lib | wc -l)" -eq 6 \
 && cp core/VARIABLES.csv /out/VARIABLES.csv

# ---------------------------------------------------------------- stage 3
FROM debian:${DEBIAN_TAG} AS runtime
RUN apt-get update \
 && apt-get install -y --no-install-recommends libstdc++6 procps nftables \
 && rm -rf /var/lib/apt/lists/*
COPY --from=program /out/lib/ /usr/local/lib/
RUN ldconfig
WORKDIR /opt/openplc
COPY --from=program /out/openplc /out/VARIABLES.csv /opt/openplc/
COPY plc/mbconfig.cfg.in plc/entrypoint.sh plc/dnp3.cfg docker/fw.sh /opt/openplc/
RUN chmod +x /opt/openplc/entrypoint.sh /opt/openplc/openplc /opt/openplc/fw.sh

# 502: Modbus TCP server (Level-2 side), 20000: DNP3 outstation
EXPOSE 502 20000
# host firewall (FW_RULES, needs CAP_NET_ADMIN) then the runtime
ENTRYPOINT ["/opt/openplc/fw.sh", "/opt/openplc/entrypoint.sh"]
