#!/usr/bin/env bash
# Run on the PROXMOX HOST (not inside any container). Creates the DeClankify LXC.
#   CTID=<id> TEMPLATE=<storage:vztmpl/...> DATA_STORAGE=<pool> tools/create-lxc.sh [--apply]
# Dry-run by default: prints the pct command and exits. Nothing is created without --apply.
set -euo pipefail

# --- values to set (env vars override) ---------------------------------------
CTID="${CTID:-}"                                  # required. Next free id: pvesh get /cluster/nextid
TEMPLATE="${TEMPLATE:-}"                          # required. e.g. local:vztmpl/ubuntu-26.04-standard_26.04-1_amd64.tar.zst
                                                  # (exact name: pveam list local; Debian 13 templates also work)
CT_OSTYPE="${CT_OSTYPE:-}"                        # default: from the template name (ubuntu-* -> ubuntu, debian-* -> debian)
ROOTFS_STORAGE="${ROOTFS_STORAGE:-local-lvm}"
ROOTFS_GB="${ROOTFS_GB:-16}"
DATA_STORAGE="${DATA_STORAGE:-}"                  # required. The storage pool for client audio (pvesm status)
DATA_GB="${DATA_GB:-200}"                         # PLACEHOLDER: size from the MB/min measurement (spike S3)
BRIDGE="${BRIDGE:-vmbr0}"
GATEWAY="${GATEWAY:-192.168.1.1}"
IP_CIDR="${IP_CIDR:-}"                            # default <GATEWAY's /24>.<CTID>/24 (CT id = last octet)
CORES="${CORES:-2}"
MEMORY_MB="${MEMORY_MB:-4096}"                    # Will, 2026-11-24: 4 GB for headroom
SWAP_MB="${SWAP_MB:-512}"
# Docker in an unprivileged LXC needs these. Compare with an LXC that already runs Docker:  pct config <id> | grep features
FEATURES="${FEATURES:-nesting=1,keyctl=1}"
SSH_KEY_FILE="${SSH_KEY_FILE:-}"                  # optional public key file for root login
# -----------------------------------------------------------------------------

APPLY=0
for a in "$@"; do
  case "$a" in
    --apply) APPLY=1 ;;
    -h|--help) sed -n '2,4p' "$0"; exit 0 ;;
    *) echo "unknown argument: $a" >&2; exit 2 ;;
  esac
done

[ -n "$CTID" ]     || { echo "Set CTID (see: pvesh get /cluster/nextid)" >&2; exit 2; }
[ -n "$TEMPLATE" ] || { echo "Set TEMPLATE (see: pveam list local)" >&2; exit 2; }
[ -n "$DATA_STORAGE" ] || { echo "Set DATA_STORAGE to the storage pool for client audio (see: pvesm status)" >&2; exit 2; }
case "$CTID" in (*[!0-9]*|'') echo "CTID must be a number" >&2; exit 2 ;; esac
if [ "$CTID" -lt 100 ] || [ "$CTID" -gt 254 ]; then
  echo "CTID $CTID would break the <prefix>.<CTID> address pattern; set IP_CIDR explicitly." >&2; exit 2
fi
IP_CIDR="${IP_CIDR:-${GATEWAY%.*}.${CTID}/24}"
if [ -z "$CT_OSTYPE" ]; then
  case "${TEMPLATE##*/}" in
    ubuntu-*) CT_OSTYPE=ubuntu ;;
    debian-*) CT_OSTYPE=debian ;;
    *) echo "Cannot tell the OS from TEMPLATE; set CT_OSTYPE=ubuntu or CT_OSTYPE=debian" >&2; exit 2 ;;
  esac
fi

cmd=(pct create "$CTID" "$TEMPLATE"
  --hostname DeClankify
  --ostype "$CT_OSTYPE"
  --unprivileged 1
  --features "$FEATURES"
  --cores "$CORES" --memory "$MEMORY_MB" --swap "$SWAP_MB"
  --rootfs "${ROOTFS_STORAGE}:${ROOTFS_GB}"
  --mp0 "${DATA_STORAGE}:${DATA_GB},mp=/srv/declankify,backup=1"
  --net0 "name=eth0,bridge=${BRIDGE},ip=${IP_CIDR},gw=${GATEWAY}"
  --onboot 1
  --tags declankify)
[ -n "$SSH_KEY_FILE" ] && cmd+=(--ssh-public-keys "$SSH_KEY_FILE")

echo "Planned command:"
printf '  %q' "${cmd[@]}"; echo
if [ "$APPLY" -ne 1 ]; then
  echo "Dry run only. Re-run with --apply to create the container (it will NOT be started)."
  exit 0
fi

command -v pct >/dev/null || { echo "pct not found: run this on the Proxmox host." >&2; exit 1; }
if pct status "$CTID" >/dev/null 2>&1; then echo "CT $CTID already exists. Refusing." >&2; exit 1; fi
"${cmd[@]}"
cat <<NEXT

Created CT $CTID (stopped). Next, on this host:
  pct start $CTID
  # build the one-file installer from the repo root (tools/make-installer.sh), then:
  pct push $CTID dist/declankify-install.sh /root/declankify-install.sh
  pct enter $CTID      # then, in that real terminal (the upload token prints there once):
                       #   bash /root/declankify-install.sh --dry-run --client <slug>
                       #   bash /root/declankify-install.sh --client <slug>
  # The README's Install section has the rest (agent home, client settings, review page, Funnel).
NEXT
