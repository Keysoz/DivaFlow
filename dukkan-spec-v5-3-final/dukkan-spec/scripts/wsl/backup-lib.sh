#!/bin/bash
# Pure helpers for the Dukkan backup scripts (TASK-E-17 Phase 1).
# Sourced by backup.sh; no side effects.

# gfs_select_keep <daily_n> <weekly_n> <monthly_n>
# Reads archive ids (YYYYMMDDTHHMMSSZ, one per line) on stdin and prints the
# ids to KEEP: the union of the newest <daily_n> archives, the newest archive
# of each of the last <weekly_n> ISO weeks and the newest of each of the last
# <monthly_n> months. Each archive is kept once (no weekly/monthly copies).
# The newest archive is always kept.
gfs_select_keep() {
	local daily_n="${1:?}" weekly_n="${2:?}" monthly_n="${3:?}"
	local ids=()
	local line
	while IFS= read -r line; do
		[ -n "$line" ] && ids+=("$line")
	done
	[ "${#ids[@]}" -eq 0 ] && return 0

	local sorted_str
	sorted_str="$(printf '%s\n' "${ids[@]}" | sort -r)"
	local sorted=()
	while IFS= read -r line; do sorted+=("$line"); done <<<"$sorted_str"

	declare -A keep=()
	local i id
	for ((i = 0; i < daily_n && i < ${#sorted[@]}; i++)); do
		keep["${sorted[$i]}"]=1
	done

	# Weekly/monthly buckets follow the store business timezone (Africa/Cairo),
	# not the UTC date embedded in the archive ID: a 02:00 Cairo backup in DST
	# is 23:00 UTC on the previous day (DEC-185).
	local gfs_tz="${DUKKAN_BACKUP_TZ:-Africa/Cairo}"
	local -A seen_week=() seen_month=()
	local weeks_seen=0 months_seen=0 week month stamp local_date
	for id in "${sorted[@]}"; do
		stamp="${id:0:4}-${id:4:2}-${id:6:2} ${id:9:2}:${id:11:2}:${id:13:2} UTC"
		local_date="$(TZ="$gfs_tz" date -d "$stamp" +%Y-%m-%d 2>/dev/null || printf '%s' "${id:0:4}-${id:4:2}-${id:6:2}")"
		week="$(TZ="$gfs_tz" date -d "$stamp" +%G-W%V 2>/dev/null || printf '%s' "${id:0:4}-W${id:4:2}")"
		if [ -z "${seen_week[$week]:-}" ]; then
			seen_week["$week"]=1
			weeks_seen=$((weeks_seen + 1))
			if [ "$weeks_seen" -le "$weekly_n" ]; then
				keep["$id"]=1
			fi
		fi
		month="${local_date:0:7}"
		if [ -z "${seen_month[$month]:-}" ]; then
			seen_month["$month"]=1
			months_seen=$((months_seen + 1))
			if [ "$months_seen" -le "$monthly_n" ]; then
				keep["$id"]=1
			fi
		fi
	done

	printf '%s\n' "${sorted[@]}" | while IFS= read -r id; do
		[ -n "${keep[$id]:-}" ] && printf '%s\n' "$id"
	done
	return 0
}
