# Conveyor drive M1 as an EtherNet/IP adapter: the OpENer stack (POSIX port)
# with this repository's drive application (enip/conveyor_drive.c) in place of
# OpENer's sample application.
#
# Stage 1 fetches OpENer at a pinned commit (adapted BSD licence, see
#         README "Licences"), sets the identity object values and a 1 ms
#         timer tick, and builds it with gcc/cmake.
# Stage 2 is a slim runtime: the static OpENer binary, nftables and fw.sh.
#
# Build context: the repository root (see docker-compose.yml).

ARG DEBIAN_TAG=trixie-slim

FROM debian:${DEBIAN_TAG} AS build
ARG OPENER_REPO=https://github.com/EIPStackGroup/OpENer.git
# Pinned so the build is reproducible (master as of 2026-11-09).
ARG OPENER_COMMIT=fb90c9918081c184b1876ce0c893168cf8b5653c

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates gcc libc6-dev cmake make \
 && rm -rf /var/lib/apt/lists/*

RUN git init -q /opener \
 && cd /opener \
 && git remote add origin "${OPENER_REPO}" \
 && git fetch -q --depth 1 origin "${OPENER_COMMIT}" \
 && git checkout -q FETCH_HEAD

COPY enip/conveyor_drive.c /opener/source/src/ports/POSIX/sample_application/sampleapplication.c
# OpENer services its connections once per timer tick; 1 ms instead of the
# default 10 ms lets T->O production follow a 10 ms RPI without 10 ms steps.
RUN conf=/opener/source/src/ports/POSIX/sample_application/opener_user_conf.h \
 && sed -i 's/kOpenerTimerTickInMilliSeconds = 10;/kOpenerTimerTickInMilliSeconds = 1;/' "$conf" \
 && grep -q 'kOpenerTimerTickInMilliSeconds = 1;' "$conf"

# Identity object: vendor id 0 (no ODVA vendor id; this is a simulation),
# device type 0x2B generic device (keyable), product code 1.
RUN mkdir /build && cd /build \
 && cmake -DCMAKE_C_COMPILER=gcc -DOpENer_PLATFORM:STRING=POSIX -DCMAKE_BUILD_TYPE:STRING=Release \
          -DBUILD_SHARED_LIBS:BOOL=OFF \
          -DOpENer_Device_Config_Vendor_Id=0 -DOpENer_Device_Config_Device_Type=43 \
          -DOpENer_Device_Config_Product_Code=1 \
          "-DOpENer_Device_Config_Device_Name=icit conveyor drive M1 (sim)" \
          /opener/source > /tmp/cmake.log \
 && make -j"$(nproc)" > /tmp/make.log 2>&1 || (tail -n 60 /tmp/make.log; exit 1) \
 && cp "$(find /build -type f -name OpENer -perm -u+x | head -1)" /OpENer \
 && cp /opener/license.txt /OPENER_LICENSE.txt

FROM debian:${DEBIAN_TAG} AS runtime
RUN apt-get update \
 && apt-get install -y --no-install-recommends nftables \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/enip
COPY --from=build /OpENer /OPENER_LICENSE.txt /opt/enip/
COPY docker/fw.sh /usr/local/bin/fw.sh
RUN chmod +x /usr/local/bin/fw.sh /opt/enip/OpENer
# 44818/tcp explicit messaging, 44818/udp ListIdentity, 2222/udp Class 1 I/O
EXPOSE 44818/tcp 44818/udp 2222/udp
# OpENer ends cleanly on SIGINT/SIGHUP, not on SIGTERM
STOPSIGNAL SIGINT
ENTRYPOINT ["/usr/local/bin/fw.sh"]
CMD ["/opt/enip/OpENer", "eth0"]
