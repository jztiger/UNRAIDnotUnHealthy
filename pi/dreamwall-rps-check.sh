#!/bin/bash
# Keeps RPS (Receive Packet Steering) on for the Dream Wall's fiber port and switch.
# Without it, VPN downloads push ping from 8 ms to 60-100 ms (found 2026-12-22).
# The SSH key is restricted on the Dream Wall: it can only run the check-and-set there.
# Log: ~/dreamwall-rps/check.log (only changes and failures are written)
D="$HOME/dreamwall-rps"; LOG="$D/check.log"; STATE="$D/last-status"
out=$(timeout 30 ssh -T -i "$D/id_ed25519" -o IdentitiesOnly=yes -o BatchMode=yes \
  -o ConnectTimeout=10 -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$D/known_hosts" \
  root@192.168.0.1 2>&1); rc=$?
if [ $rc -eq 0 ] && [[ "$out" == ok* ]]; then s="ok"
elif [ $rc -eq 0 ] && [[ "$out" == reapplied* ]]; then s="$out"
else s="FAILED rc=$rc $(echo "$out" | tail -1)"; fi
# log every re-apply, and any change of status
if [[ "$s" == reapplied* ]] || [ "$s" != "$(cat "$STATE" 2>/dev/null)" ]; then
  echo "$(date '+%F %T') $s" >> "$LOG"; fi
echo "$s" > "$STATE"
# Status for vmagent (served by the dreamwall-rps-metrics container)
M="$D/metrics"; mkdir -p "$M"; now=$(date +%s)
[[ "$s" == reapplied* ]] && echo "$now" > "$D/last-reapplied"
ok=1; [[ "$s" == FAILED* ]] && ok=0
{ echo "# TYPE dreamwall_rps_check_ok gauge"; echo "dreamwall_rps_check_ok $ok"
  echo "# TYPE dreamwall_rps_check_timestamp_seconds gauge"; echo "dreamwall_rps_check_timestamp_seconds $now"
  echo "# TYPE dreamwall_rps_reapplied_timestamp_seconds gauge"
  echo "dreamwall_rps_reapplied_timestamp_seconds $(cat "$D/last-reapplied" 2>/dev/null || echo 0)"
} > "$M/.rps.tmp" && mv "$M/.rps.tmp" "$M/rps.prom"
