#!/usr/bin/env bash
# Isolate Troubadour sandbox containers from the host machine, sibling sandboxes,
# and all private/LAN/overlay subnets while preserving public internet access
# (including outbound encrypted VPN tunnels established inside a sandbox).
#
# Usage:
#   sudo scripts/sandbox_firewall.sh apply   [network_name]
#   sudo scripts/sandbox_firewall.sh remove  [network_name]
#   sudo scripts/sandbox_firewall.sh status  [network_name]
#
# Rules live in dedicated subchains (TB_SB_INPUT, TB_SB_EGRESS) jumped from
# INPUT and DOCKER-USER so re-running is idempotent and removal never touches
# any unrelated host firewall rule.
set -euo pipefail

ACTION="${1:-status}"
NET_NAME="${2:-troubadour}"
TAG="troubadour-sandbox-egress"

PRIVATE_V4=(
  10.0.0.0/8
  100.64.0.0/10
  127.0.0.0/8
  169.254.0.0/16
  172.16.0.0/12
  192.168.0.0/16
  224.0.0.0/4
  240.0.0.0/4
)

PRIVATE_V6=(
  ::1/128
  fc00::/7
  fe80::/10
  ff00::/8
)

bridge_name() {
  local net_id="$1" br_opt="$2"
  if [[ -n "$br_opt" && "$br_opt" != "<no value>" ]]; then
    echo "$br_opt"
  else
    echo "br-${net_id:0:12}"
  fi
}

# Keep diagnostics for status. An unreadable option is not a default bridge.
status_bridge() {
  local net_id br_opt
  net_id="$(docker network inspect -f '{{.Id}}' "$NET_NAME")" || return 1
  [[ -n "$net_id" ]] || return 1
  br_opt="$(docker network inspect -f '{{index .Options "com.docker.network.bridge.name"}}' "$NET_NAME")" || return 1
  bridge_name "$net_id" "$br_opt"
}

inspect_chain() {
  local bin="$1" family="$2" parent="$3" chain="$4" br="$5" rc=0
  echo "--- $family $chain ---"
  if ! "$bin" -L "$chain" -n -v; then
    echo "$family $chain contents unverified" >&2
    rc=1
  fi
  if ! "$bin" -C "$parent" -i "$br" -j "$chain" -m comment --comment "$TAG"; then
    echo "$family $parent jump to $chain unverified" >&2
    rc=1
  fi
  return "$rc"
}

detect_bridge() {
  local net_id br_opt
  net_id="$(docker network inspect -f '{{.Id}}' "$NET_NAME" 2>/dev/null || true)"
  if [[ -z "$net_id" ]]; then
    echo "error: docker network '$NET_NAME' not found" >&2
    exit 1
  fi
  br_opt="$(docker network inspect -f '{{index .Options "com.docker.network.bridge.name"}}' "$NET_NAME" 2>/dev/null || true)"
  bridge_name "$net_id" "$br_opt"
}

clear_chain() {
  local bin="$1" parent="$2" sub="$3" br="$4"
  while "$bin" -D "$parent" -i "$br" -j "$sub" -m comment --comment "$TAG" 2>/dev/null; do :; done
  if "$bin" -L "$sub" -n >/dev/null 2>&1; then
    "$bin" -F "$sub"
    "$bin" -X "$sub" 2>/dev/null || true
  fi
}

apply_v4() {
  local br="$1"
  iptables -N DOCKER-USER 2>/dev/null || true
  clear_chain iptables INPUT TB_SB_INPUT "$br"
  clear_chain iptables DOCKER-USER TB_SB_EGRESS "$br"

  # 1. Block sandbox -> host machine (allow return traffic for host->sandbox noVNC/exec)
  iptables -N TB_SB_INPUT
  iptables -A TB_SB_INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
  iptables -A TB_SB_INPUT -j DROP -m comment --comment "$TAG:block-host"
  iptables -I INPUT 1 -i "$br" -j TB_SB_INPUT -m comment --comment "$TAG"

  # 2. Block sandbox -> sibling sandboxes & all private/LAN/overlay subnets; allow public internet
  iptables -N TB_SB_EGRESS
  iptables -A TB_SB_EGRESS -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
  iptables -A TB_SB_EGRESS -o "$br" -j DROP -m comment --comment "$TAG:block-icc"
  for cidr in "${PRIVATE_V4[@]}"; do
    iptables -A TB_SB_EGRESS -d "$cidr" -j DROP -m comment --comment "$TAG:block-private"
  done
  iptables -A TB_SB_EGRESS -j RETURN
  iptables -I DOCKER-USER 1 -i "$br" -j TB_SB_EGRESS -m comment --comment "$TAG"
}

apply_v6() {
  command -v ip6tables >/dev/null 2>&1 || return 0
  local br="$1"
  ip6tables -N DOCKER-USER 2>/dev/null || true
  clear_chain ip6tables INPUT TB_SB_INPUT "$br"
  clear_chain ip6tables DOCKER-USER TB_SB_EGRESS "$br"

  ip6tables -N TB_SB_INPUT
  ip6tables -A TB_SB_INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
  ip6tables -A TB_SB_INPUT -j DROP -m comment --comment "$TAG:block-host"
  ip6tables -I INPUT 1 -i "$br" -j TB_SB_INPUT -m comment --comment "$TAG"

  ip6tables -N TB_SB_EGRESS
  ip6tables -A TB_SB_EGRESS -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
  ip6tables -A TB_SB_EGRESS -o "$br" -j DROP -m comment --comment "$TAG:block-icc"
  for cidr in "${PRIVATE_V6[@]}"; do
    ip6tables -A TB_SB_EGRESS -d "$cidr" -j DROP -m comment --comment "$TAG:block-private"
  done
  ip6tables -A TB_SB_EGRESS -j RETURN
  ip6tables -I DOCKER-USER 1 -i "$br" -j TB_SB_EGRESS -m comment --comment "$TAG"
}

enable_bridge_netfilter() {
  # Required so same-bridge container-to-container frames traverse DOCKER-USER
  # (where TB_SB_EGRESS drops -i $br -o $br), even on bridges created before
  # Docker's enable_icc=false option was set.
  if [[ ! -e /proc/sys/net/bridge/bridge-nf-call-iptables ]]; then
    modprobe br_netfilter 2>/dev/null || true
  fi
  if [[ -e /proc/sys/net/bridge/bridge-nf-call-iptables ]]; then
    sysctl -qw net.bridge.bridge-nf-call-iptables=1 || true
  fi
  if [[ -e /proc/sys/net/bridge/bridge-nf-call-ip6tables ]]; then
    sysctl -qw net.bridge.bridge-nf-call-ip6tables=1 || true
  fi
}

case "$ACTION" in
  apply)
    BR="$(detect_bridge)"
    enable_bridge_netfilter
    apply_v4 "$BR"
    apply_v6 "$BR"
    echo "Applied sandbox egress + host isolation firewall on bridge $BR ($NET_NAME)."
    ;;
  remove)
    BR="$(detect_bridge)"
    clear_chain iptables INPUT TB_SB_INPUT "$BR"
    clear_chain iptables DOCKER-USER TB_SB_EGRESS "$BR"
    if command -v ip6tables >/dev/null 2>&1; then
      clear_chain ip6tables INPUT TB_SB_INPUT "$BR"
      clear_chain ip6tables DOCKER-USER TB_SB_EGRESS "$BR"
    fi
    echo "Removed sandbox firewall rules for bridge $BR ($NET_NAME)."
    ;;
  status)
    BR="$(status_bridge)" || { echo "Docker bridge unverified" >&2; exit 1; }
    echo "Bridge: $BR ($NET_NAME)"
    rc=0
    for bin in iptables ip6tables; do
      family=IPv4
      if [[ "$bin" == ip6tables ]]; then family=IPv6; fi
      inspect_chain "$bin" "$family" INPUT TB_SB_INPUT "$BR" || rc=1
      inspect_chain "$bin" "$family" DOCKER-USER TB_SB_EGRESS "$BR" || rc=1
    done
    exit "$rc"
    ;;
  *)
    echo "Usage: $0 {apply|remove|status} [docker_network_name]" >&2
    exit 2
    ;;
esac
