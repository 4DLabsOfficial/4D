#!/usr/bin/env bash
# Independent test relay. Refuse SSH after a physical egress/network change.
set -euo pipefail
unset ALL_PROXY all_proxy HTTP_PROXY HTTPS_PROXY http_proxy https_proxy
: "${EXPECTED_EGRESS_IP:?Set the approved egress IP}"
: "${RELAY_BIND_IP:?Set the local bind IP}"
: "${RELAY_INTERFACE:?Set the local network interface}"
: "${RELAY_SSH_HOST:?Set your SSH host alias}"
actual_ip="$(curl -4 --noproxy '*' --interface "$RELAY_INTERFACE" --connect-timeout 5 --max-time 10 -fsS https://ifconfig.me/ip)"
if [[ "$actual_ip" != "$EXPECTED_EGRESS_IP" ]]; then
    echo 'Physical egress changed; test relay will not connect. Revalidate with the user.' >&2
    exit 1
fi
exec /usr/bin/ssh -N -T -o BatchMode=yes -o "BindAddress=$RELAY_BIND_IP" \
    -o ProxyCommand=none -o ProxyJump=none -o ControlPath=none \
    -o ConnectTimeout=10 -o ExitOnForwardFailure=yes \
    -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
       -L 127.0.0.1:18771:127.0.0.1:18771 "$RELAY_SSH_HOST"
