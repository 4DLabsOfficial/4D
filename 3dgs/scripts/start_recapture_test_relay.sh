#!/usr/bin/env bash
# Independent test relay. Refuse SSH after a physical egress/network change.
set -euo pipefail
unset ALL_PROXY all_proxy HTTP_PROXY HTTPS_PROXY http_proxy https_proxy
actual_ip="$(curl -4 --noproxy '*' --interface enp4s0 --connect-timeout 5 --max-time 10 -fsS https://ifconfig.me/ip)"
if [[ "$actual_ip" != '114.64.236.231' ]]; then
    echo 'Physical egress changed; test relay will not connect. Revalidate with the user.' >&2
    exit 1
fi
exec /usr/bin/ssh -N -T -o BatchMode=yes -o BindAddress=10.5.37.61 \
    -o ProxyCommand=none -o ProxyJump=none -o ControlPath=none \
    -o ConnectTimeout=10 -o ExitOnForwardFailure=yes \
    -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
    -L 10.42.0.1:18771:127.0.0.1:18771 \
    -L 127.0.0.1:18771:127.0.0.1:18771 a100
