#!/bin/sh
# Host firewall for a boundary service, applied in the container's own
# network namespace (needs CAP_NET_ADMIN on the container, nothing on the
# host), then exec the service.
#
#   FW_RULES="502,20000=172.30.20.0/24"        ports=allowed source subnet
#   FW_RULES="4840=172.30.30.0/24;8080=10.0.0.0/8"   several rules
#   FW_RULES="44818=172.30.10.2,172.30.10.99;udp:44818,2222=172.30.10.2"
#                                    several sources; udp: prefix = UDP ports
#
# For each rule: TCP (or UDP) to those ports is accepted from the listed
# sources and from loopback, and dropped (counted) from anywhere else. Other
# traffic is not touched. The applied ruleset is printed to the log.
set -eu
if [ -n "${FW_RULES:-}" ]; then
    rules=""
    drops=""
    IFS=';'
    for r in ${FW_RULES}; do
        ports="${r%%=*}"
        net="${r#*=}"
        proto=tcp
        case "${ports}" in
            udp:*) proto=udp; ports="${ports#udp:}" ;;
            tcp:*) ports="${ports#tcp:}" ;;
        esac
        rules="${rules}        ${proto} dport { ${ports} } ip saddr { ${net} } accept
"
        drops="${drops}        ${proto} dport { ${ports} } counter drop
"
    done
    unset IFS
    nft -f - <<NFT
table inet hostfw {
    chain input {
        type filter hook input priority 0; policy accept;
        iif "lo" accept
        ct state established,related accept
${rules}${drops}    }
}
NFT
    echo "fw: applied"
    nft list table inet hostfw
fi
exec "$@"
