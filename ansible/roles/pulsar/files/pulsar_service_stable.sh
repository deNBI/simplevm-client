#!/bin/bash
# Usage: pulsar_service_stable.sh UNIT [INTERVAL]
# Exit 0 when UNIT is active and keeps the same main process for 10 checks,
# INTERVAL seconds apart (default 3). A service that crashes right after start
# is restarted by systemd (Restart=always), so "active" alone is not enough: a
# new main PID means it died in between.
set -u
unit=$1
interval=${2:-3}

pid=$(systemctl show -p MainPID --value "$unit")
if [ "$(systemctl is-active "$unit")" != active ] || [ "$pid" = 0 ]; then
  echo "$unit is not running"
  exit 1
fi
for _ in $(seq 10); do
  sleep "$interval"
  if [ "$(systemctl is-active "$unit")" != active ]; then
    echo "$unit stopped"
    exit 1
  fi
  if [ "$(systemctl show -p MainPID --value "$unit")" != "$pid" ]; then
    echo "$unit restarted (it keeps crashing)"
    exit 1
  fi
done
echo "$unit is running"
