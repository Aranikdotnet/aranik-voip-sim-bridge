#!/usr/bin/env bash
# Existing gateway only: no image creation, bond deletion, voice-module reload,
# active-call restart, global Docker restart, or queue replay.
# Run as root. Success marker: VOIP_RECOVERY_READY; diagnostic: VOIP_RECOVERY_*
set -euo pipefail
exec 9>/run/lock/voip-gateway-recovery.lock
flock -n 9 || exit 0
if test -e /run/voip-gateway-maintenance; then
    age=$(( $(date +%s) - $(stat -c %Y /run/voip-gateway-maintenance) ))
    if test "$age" -lt 900; then echo VOIP_RECOVERY_MAINTENANCE_SKIP; exit 0; fi
fi
state="$(docker inspect asterisk-mobile --format '{{.State.Status}}' 2>/dev/null)" || {
    echo VOIP_RECOVERY_CONTAINER_MISSING_NO_RECREATE; exit 1;
}
if systemctl is-active --quiet bluetooth; then
    if test "$state" = running; then
        calls="$(timeout 8 docker exec asterisk-mobile asterisk -rx 'core show channels count' 2>/dev/null)" || {
            echo VOIP_RECOVERY_UNKNOWN_CALLS_SKIP; exit 0;
        }
        printf '%s\n' "$calls" | grep -qx '0 active channels' || {
            echo VOIP_RECOVERY_ACTIVE_CALL_SKIP; exit 0;
        }
    fi
    systemctl stop bluetooth
    echo VOIP_RECOVERY_HOST_BT_STOPPED
fi
case "$state" in
    exited|created)
        docker start asterisk-mobile >/dev/null
        echo VOIP_RECOVERY_EXISTING_CONTAINER_STARTED
        ;;
    running|restarting) ;;
    *) echo "VOIP_RECOVERY_CONTAINER_STATE_${state}_REQUIRES_OPERATOR"; exit 1 ;;
esac
for unit in wg-quick@wg-voip.service voip-sms-gateway.service; do
    if ! systemctl is-active --quiet "$unit"; then
        systemctl reset-failed "$unit" 2>/dev/null || true
        systemctl start "$unit"
        echo "VOIP_RECOVERY_UNIT_STARTED=$unit"
    fi
done
echo VOIP_RECOVERY_READY
