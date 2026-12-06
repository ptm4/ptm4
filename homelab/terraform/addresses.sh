#!/usr/bin/env bash
# addresses.sh: who has which VM address, on every hypervisor at once.
#
#   bash homelab/terraform/addresses.sh          list every VM address and the next free one
#   bash homelab/terraform/addresses.sh check    same, and exit 1 if two VMs claim one address
#                                                or an address is outside the VM block
#
# There is no separate list to maintain: the VM folders ARE the list. The script reads
# ip_last from every homelab/hosts/<host>/deployments/<name>/main.tf (folders starting with
# "_" and folders without ip_last, such as base, are skipped). Addresses held for something
# that has no VM folder go in reserved-addresses.txt next to this script.
#
# Why across hosts: every hypervisor draws from the same block, 192.168.1.200 to .253, and a
# VM's MAC is derived from its address, so the same number on two hosts would clash twice.
# The repo checks and run.sh call "check", so a push with a clash is refused before
# anything is created.
set -euo pipefail

homelab="$(cd "$(dirname "$0")/.." && pwd)"
lo=200
hi=253
mode="${1:-list}"
case "$mode" in list|check) ;; *) echo "usage: addresses.sh [list|check]"; exit 1 ;; esac

rows="$(
  for f in "$homelab"/hosts/*/deployments/*/main.tf; do
    [ -e "$f" ] || continue
    dep="$(dirname "$f")"
    name="$(basename "$dep")"
    case "$name" in _*) continue ;; esac
    host="$(basename "$(dirname "$(dirname "$dep")")")"
    n="$(sed -nE 's/^[[:space:]]*ip_last[[:space:]]*=[[:space:]]*([0-9]+).*/\1/p' "$f" | head -1)"
    [ -n "$n" ] || continue
    printf '%s\t%s\t%s\tfolder\n' "$n" "$host" "$name"
  done
  reserved="$homelab/terraform/reserved-addresses.txt"
  if [ -f "$reserved" ]; then
    sed -E 's/#.*//' "$reserved" | awk 'NF >= 3 { printf "%s\t%s\t%s\treserved\n", $1, $2, $3 }'
  fi
)"
rows="$(printf '%s\n' "$rows" | sed '/^$/d' | sort -n)"

printf '%-16s %-8s %-20s %s\n' address host name from
[ -z "$rows" ] || printf '%s\n' "$rows" | awk -F'\t' '{ printf "%-16s %-8s %-20s %s\n", "192.168.1." $1, $2, $3, $4 }'

bad=0
clashes="$(printf '%s\n' "$rows" | awk -F'\t' 'NF { key=$2"/"$3; if (!(($1,key) in seen)) { seen[$1,key]=1; who[$1]=who[$1] " " key; cnt[$1]++ } } END { for (n in cnt) if (cnt[n] > 1) print "192.168.1." n " is claimed by:" who[n] }')"
if [ -n "$clashes" ]; then printf '%s\n' "$clashes" | sed 's/^/CLASH: /'; bad=1; fi
outside="$(printf '%s\n' "$rows" | awk -F'\t' -v lo="$lo" -v hi="$hi" 'NF && ($1 < lo || $1 > hi) { print "192.168.1." $1 " (" $2 "/" $3 ") is outside ." lo " to ." hi }')"
if [ -n "$outside" ]; then printf '%s\n' "$outside" | sed 's/^/OUT OF BLOCK: /'; bad=1; fi

next="$(printf '%s\n' "$rows" | awk -F'\t' -v lo="$lo" -v hi="$hi" 'NF { used[$1]=1 } END { for (i=lo; i<=hi; i++) if (!(i in used)) { print i; exit } }')"
if [ -n "$next" ]; then echo "next free: 192.168.1.$next"; else echo "next free: none, the block is full"; fi

if [ "$mode" = check ] && [ "$bad" = 1 ]; then exit 1; fi
