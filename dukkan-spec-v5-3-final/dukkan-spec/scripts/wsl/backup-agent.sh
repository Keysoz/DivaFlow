#!/bin/bash
# Dukkan Backup Agent (DEC-181): host-side bridge for the Backup Center GUI.
#
# The Frappe backend container shares one directory with the host
# (DUKKAN_BACKUP_CONTROL_DIR, default /opt/dukkan/backup-control). The GUI
# (dukkan_guard.backup_center) writes validated request JSON files into
# requests/ and reads responses/ + status.json. This agent runs as root on
# the store host (systemd unit or the "Dukkan Backup Agent" Windows task)
# and is the ONLY component that executes backup/cloud commands.
#
# Allowlist only: cloud_connect_start, cloud_connect_poll,
# cloud_connect_paste, cloud_connect_token, cloud_list_folders,
# cloud_disconnect, cloud_save_settings, cloud_test, cloud_sync_now,
# backup_now, restore_test_run, restore_production_run, cloud_job_poll,
# get_status. Request fields
# are validated with jq + regexes; no request value is ever passed to a
# shell unsanitised, and no token or pasted code is ever written to a
# response, status file, or log. OAuth tokens stay in rclone's config
# file (0600) on the host.
set -uo pipefail

CONTROL_DIR="${DUKKAN_BACKUP_CONTROL_DIR:-/opt/dukkan/backup-control}"
STATE_DIR="${DUKKAN_BACKUP_AGENT_STATE:-/var/lib/dukkan-backup-agent}"
CONFIG_ENV="${DUKKAN_BACKUP_CONFIG_ENV:-/etc/dukkan-backup/config.env}"
RCLONE_CONFIG_FILE="${DUKKAN_RCLONE_CONFIG:-$HOME/.config/rclone/rclone.conf}"
CLOUD_SYNC_SCRIPT="${DUKKAN_CLOUD_SYNC_SCRIPT:-/opt/dukkan/cloud-sync.sh}"
BACKUP_JOB_SCRIPT="${DUKKAN_BACKUP_JOB_SCRIPT:-/opt/dukkan/backup-job.sh}"
RESTORE_TEST_SCRIPT="${DUKKAN_RESTORE_TEST_SCRIPT:-/opt/dukkan/restore-test.sh}"
RESTORE_PRODUCTION_SCRIPT="${DUKKAN_RESTORE_PRODUCTION_SCRIPT:-/opt/dukkan/restore-production.sh}"
BACKUP_ROOT="${DUKKAN_BACKUP_ROOT:-/srv/dukkan-backups}"
AGE_PRIVATE_KEY_FILE="${DUKKAN_AGE_PRIVATE_KEY_FILE:-/etc/dukkan-backup/age-private.key}"
CONNECT_TIMEOUT="${DUKKAN_CONNECT_TIMEOUT:-600}"

mkdir -p "$CONTROL_DIR/requests" "$CONTROL_DIR/responses" "$STATE_DIR" \
	"$(dirname "$CONFIG_ENV")" "$(dirname "$RCLONE_CONFIG_FILE")" 2>/dev/null || true
# The backend container writes request files as uid 1000 (group root) and must
# read responses/status.json back. mktemp files are 0600, so the shared dirs
# are group-writable/setgid (2775) and every file this agent publishes is
# chmodded 0664 in atomic_write/cfg_set before the rename (DEC-184).
chmod 2775 "$CONTROL_DIR" "$CONTROL_DIR/requests" "$CONTROL_DIR/responses" 2>/dev/null || true
if getent group root >/dev/null 2>&1; then
	chgrp root "$CONTROL_DIR" "$CONTROL_DIR/requests" "$CONTROL_DIR/responses" 2>/dev/null || true
fi

# Single instance (systemd unit and Windows task may both try to start it).
exec 9>"$STATE_DIR/agent.lock"
flock -n 9 || { echo "backup-agent: another instance is running" >&2; exit 0; }

command -v jq >/dev/null || { echo "backup-agent: jq is required" >&2; exit 3; }

RCLONE_BIN="${RCLONE_BIN:-}"
if [ -z "$RCLONE_BIN" ]; then
	if command -v rclone >/dev/null 2>&1; then
		RCLONE_BIN="rclone"
	elif [ -x /opt/dukkan/rclone ]; then
		RCLONE_BIN="/opt/dukkan/rclone"
	else
		RCLONE_BIN="rclone"
	fi
fi

log() {
	printf '[%s] backup-agent: %s\n' "$(TZ="${DUKKAN_BACKUP_TZ:-Africa/Cairo}" date '+%Y-%m-%dT%H:%M:%S%:z')" "$*" >>"$STATE_DIR/backup-agent.log" 2>/dev/null || true
}

cfg_get() {
	# cfg_get KEY default
	local key="$1" def="$2" val=""
	if [ -f "$CONFIG_ENV" ]; then
		val="$(grep -E "^${key}=" "$CONFIG_ENV" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '\r' | sed 's/^"//; s/"$//')"
	fi
	[ -n "$val" ] && printf '%s' "$val" || printf '%s' "$def"
}

cfg_set() {
	# cfg_set KEY VALUE — atomic rewrite preserving unrelated lines.
	local key="$1" value="$2" tmp
	tmp="$(mktemp "$(dirname "$CONFIG_ENV")/.config.env.tmp.XXXXXX")" || return 1
	if [ -f "$CONFIG_ENV" ]; then
		awk -v k="$key" -v v="$value" 'BEGIN{done=0}
			$0 ~ "^" k "=" { if (!done) { print k "=" v; done=1 } next }
			{ print }
			END { if (!done) print k "=" v }' "$CONFIG_ENV" >"$tmp"
	else
		printf '%s=%s\n' "$key" "$value" >"$tmp"
	fi
	chmod 664 "$tmp" 2>/dev/null || true
	mv -f "$tmp" "$CONFIG_ENV"
}

cloud_remote() { cfg_get DUKKAN_CLOUD_REMOTE gdrive; }
cloud_folder() { cfg_get DUKKAN_CLOUD_FOLDER DukkanStore-Backups; }

valid_remote() { [[ "$1" =~ ^[A-Za-z0-9_-]{1,32}$ ]]; }
valid_folder() {
	[[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9\ _.-]{0,63}$ ]] && [[ "$1" != *".."* ]]
}
valid_int() { [[ "$1" =~ ^[0-9]+$ ]] && [ "$1" -ge 0 ] && [ "$1" -le 365 ]; }
valid_backup_id() { [[ "$1" =~ ^[0-9]{8}T[0-9]{6}Z$ ]]; }
valid_target_site() {
	[[ "$1" =~ ^[a-z0-9][a-z0-9-]*$ ]] && [ "$1" != "dukkan.local" ] && [ "$1" != "${DUKKAN_SITE:-dukkan.local}" ]
}
google_client_id() { cfg_get DUKKAN_GOOGLE_CLIENT_ID "$(cfg_get DUKKAN_RCLONE_CLIENT_ID "")"; }
google_client_secret() { cfg_get DUKKAN_GOOGLE_CLIENT_SECRET "$(cfg_get DUKKAN_RCLONE_CLIENT_SECRET "")"; }

rclone_cmd() {
	# Always point rclone at the configured file: `config create` must write
	# the token to DUKKAN_RCLONE_CONFIG even on a first run when the file does
	# not exist yet (otherwise it lands in the default path and remote_exists
	# never sees it).
	"$RCLONE_BIN" --config "$RCLONE_CONFIG_FILE" "$@"
}
export -f rclone_cmd
export RCLONE_BIN RCLONE_CONFIG_FILE

remote_exists() {
	local remote="$1"
	[ -f "$RCLONE_CONFIG_FILE" ] || return 1
	rclone_cmd listremotes 2>/dev/null | grep -Fxq "${remote}:"
}

# Strip anything that looks like a credential from text sent to the GUI.
sanitize() {
	printf '%s' "$1" | grep -viE 'token|access_token|refresh_token|client_secret' \
		| grep -vE '^\{' | head -c 300 | tr '\n' ' '
}

atomic_write() {
	# atomic_write <path> <content>
	local path="$1" content="$2" tmp
	tmp="$(mktemp "$(dirname "$path")/.tmp.XXXXXX")" || return 1
	# mktemp creates 0600 root-owned files; the backend container (uid 1000)
	# must be able to read status.json/responses, so open them up before rename.
	chmod 664 "$tmp" 2>/dev/null || true
	printf '%s\n' "$content" >"$tmp" && mv -f "$tmp" "$path"
}

QUOTA_JSON=""
QUOTA_AT=0
refresh_quota() {
	local now remote
	now="$(date +%s)"
	[ $((now - QUOTA_AT)) -lt 60 ] && return 0
	QUOTA_AT=$now
	QUOTA_JSON=""
	remote="$(cloud_remote)"
	if remote_exists "$remote"; then
		QUOTA_JSON="$(timeout 30 bash -c 'rclone_cmd about "$1" --json' _ "${remote}:" 2>/dev/null || true)"
	fi
}

publish_status() {
	local remote folder enabled connected connect_json jobs_json quota_part
	remote="$(cloud_remote)"
	folder="$(cloud_folder)"
	enabled="$(cfg_get DUKKAN_CLOUD_ENABLED 0)"
	connected=false
	remote_exists "$remote" && connected=true
	case "$(cat "$STATE_DIR/connect.state" 2>/dev/null || echo none)" in
		pending)
			connect_json="$(jq -n \
				--arg url "$(cat "$STATE_DIR/connect.url" 2>/dev/null)" \
				--arg started "$(cat "$STATE_DIR/connect.started" 2>/dev/null)" \
				'{state:"pending", auth_url:(if $url == "" then null else $url end), started_at:$started, message:"Complete the Google sign-in in your browser."}')"
			;;
		failed)
			connect_json="$(jq -n \
				--arg message "$(cat "$STATE_DIR/connect.message" 2>/dev/null)" \
				'{state:"failed", auth_url:null, message:$message}')"
			;;
		timeout)
			connect_json='{"state":"timeout","auth_url":null,"message":"Connection timed out. Start again."}'
			;;
		*) connect_json='{"state":"none","auth_url":null,"message":""}' ;;
	esac
	jobs_json="$(jq -n \
		--argjson cloud_sync "$(job_state cloud_sync)" \
		--argjson backup "$(job_state backup)" \
		--argjson restore_test "$(job_state restore_test)" \
		--argjson restore_production "$(job_state restore_production)" \
		'{cloud_sync:$cloud_sync, backup:$backup, restore_test:$restore_test, restore_production:$restore_production}')"

	refresh_quota
	quota_part="null"
	if [ -n "$QUOTA_JSON" ] && printf '%s' "$QUOTA_JSON" | jq -e . >/dev/null 2>&1; then
		quota_part="$(printf '%s' "$QUOTA_JSON" | jq -c \
			'{free_bytes:(.free // null), total_bytes:(.total // null), used_bytes:(.used // null)}')"
	fi

	atomic_write "$CONTROL_DIR/status.json" "$(jq -n \
		--arg updated_at_utc "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
		--argjson enabled "$([ "$enabled" = "1" ] && echo true || echo false)" \
		--arg remote "$remote" \
		--arg folder "$folder" \
		--argjson daily "$(cfg_get DUKKAN_CLOUD_DAILY 7)" \
		--argjson weekly "$(cfg_get DUKKAN_CLOUD_WEEKLY 4)" \
		--argjson monthly "$(cfg_get DUKKAN_CLOUD_MONTHLY 3)" \
		--argjson connected "$connected" \
		--argjson connect "$connect_json" \
		--argjson quota "$quota_part" \
		--argjson jobs "$jobs_json" \
		--argjson local_daily "$(cfg_get DUKKAN_LOCAL_DAILY 14)" \
		--argjson local_weekly "$(cfg_get DUKKAN_LOCAL_WEEKLY 8)" \
		--argjson local_monthly "$(cfg_get DUKKAN_LOCAL_MONTHLY 12)" \
		'{schema:1, agent:"ok", updated_at_utc:$updated_at_utc,
		  cloud:{enabled:$enabled, remote:$remote, folder:$folder,
		          daily:$daily, weekly:$weekly, monthly:$monthly,
		          connected:$connected, connect:$connect, quota:$quota},
		  local:{daily:$local_daily, weekly:$local_weekly, monthly:$local_monthly},
		  jobs:$jobs}')" || true
}

job_state() {
	# job_state <cloud_sync|backup> -> JSON {state,id,started_at,message}
	local name="$1" pid started
	pid="$(cat "$STATE_DIR/job-$name.pid" 2>/dev/null || true)"
	started="$(cat "$STATE_DIR/job-$name.started" 2>/dev/null || true)"
	if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
		jq -n --arg state running --arg id "$pid" --arg started_at "$started" \
			'{state:$state, id:$id, started_at:$started_at, message:""}'
	elif [ -f "$STATE_DIR/job-$name.done" ]; then
		jq -n --arg state "$(cat "$STATE_DIR/job-$name.done")" --arg id "$pid" \
			--arg started_at "$started" \
			--arg message "$(sanitize "$(tail -3 "$STATE_DIR/job-$name.out" 2>/dev/null)")" \
			'{state:$state, id:$id, started_at:$started_at, message:$message}'
	else
		jq -n '{state:"idle", id:"", started_at:"", message:""}'
	fi
}

start_job() {
	# start_job <name> <script> [args...]>. Exit code is captured by a watcher
	# subshell so a failed job reports state "failed" (never a false "done").
	local name="$1" script="$2"
	shift 2
	if [ "$(job_state "$name" | jq -r .state)" = "running" ]; then
		return 2
	fi
	[ -f "$script" ] || { log "job $name: script missing: $script"; return 1; }
	# Tolerate a readable-but-not-executable checkout (e.g. backup-job.sh in
	# a fresh clone): run it through bash instead of refusing to start.
	local -a job_cmd=()
	if [ -x "$script" ]; then job_cmd=("$script"); else job_cmd=(bash "$script"); fi
	rm -f "$STATE_DIR/job-$name.done" "$STATE_DIR/job-$name.exit"
	printf '%s' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$STATE_DIR/job-$name.started"
	# The wrapper (not a watcher subshell, which cannot wait() for a sibling)
	# records the real exit code before exiting.
	JOB_DONE_FILE="$STATE_DIR/job-$name.done" JOB_EXIT_FILE="$STATE_DIR/job-$name.exit" \
	CONFIG_ENV="$CONFIG_ENV" setsid --wait bash -c '
		set -a; [ -f "$CONFIG_ENV" ] && . "$CONFIG_ENV"; set +a
		"$@"; rc=$?
		printf "%s" "$rc" >"$JOB_EXIT_FILE" 2>/dev/null
		if [ "$rc" = "0" ]; then printf "done" >"$JOB_DONE_FILE"; else printf "failed" >"$JOB_DONE_FILE"; fi
		exit "$rc"
	' _ "${job_cmd[@]}" "$@" >"$STATE_DIR/job-$name.out" 2>&1 </dev/null &
	printf '%s' "$!" >"$STATE_DIR/job-$name.pid"
	return 0
}

check_jobs() {
	local name pid
	for name in cloud_sync backup restore_test restore_production; do
		pid="$(cat "$STATE_DIR/job-$name.pid" 2>/dev/null || true)"
		[ -n "$pid" ] || continue
		if ! kill -0 "$pid" 2>/dev/null && [ ! -f "$STATE_DIR/job-$name.done" ]; then
			if [ -f "$STATE_DIR/job-$name.exit" ]; then
				if [ "$(cat "$STATE_DIR/job-$name.exit" 2>/dev/null)" = "0" ]; then printf 'done' >"$STATE_DIR/job-$name.done"; else printf 'failed' >"$STATE_DIR/job-$name.done"; fi
			else
				# Pid vanished with no recorded exit (killed/agent restart):
				# never report it as a successful run.
				printf 'failed' >"$STATE_DIR/job-$name.done"
			fi
		fi
	done
}

extract_auth_url() {
	grep -oE 'https://accounts\.google\.com[^[:space:]"<>]+' "$STATE_DIR/connect.out" 2>/dev/null | head -1
}

connect_session_alive() {
	local pid
	pid="$(cat "$STATE_DIR/connect.pid" 2>/dev/null || true)"
	[ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

kill_connect_session() {
	local pid
	pid="$(cat "$STATE_DIR/connect.pid" 2>/dev/null || true)"
	[ -n "$pid" ] && kill "$pid" 2>/dev/null
	# The rclone child may be in the same session; also stop the group.
	[ -n "$pid" ] && kill -- "-$(ps -o pgid= -p "$pid" 2>/dev/null | tr -d ' ')" 2>/dev/null
	rm -f "$STATE_DIR/connect.pid" "$STATE_DIR/connect.url"
}

check_connect_timeout() {
	local started now
	[ "$(cat "$STATE_DIR/connect.state" 2>/dev/null)" = "pending" ] || return 0
	connect_session_alive || return 0
	started="$(cat "$STATE_DIR/connect.started_epoch" 2>/dev/null || echo 0)"
	now="$(date +%s)"
	if [ $((now - started)) -gt "$CONNECT_TIMEOUT" ]; then
		kill_connect_session
		printf 'timeout' >"$STATE_DIR/connect.state"
		log "connect session timed out"
	fi
}

touch_connect_pending() {
	printf 'pending' >"$STATE_DIR/connect.state"
	printf '%s' "$(date +%s)" >"$STATE_DIR/connect.started_epoch"
	printf '%s' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$STATE_DIR/connect.started"
	extract_auth_url >"$STATE_DIR/connect.url" 2>/dev/null || true
}

respond() {
	# respond <id> <action> <json-payload>
	local id="$1" action="$2" payload="$3"
	atomic_write "$CONTROL_DIR/responses/${id}.json" "$(jq -n \
		--arg id "$id" --arg action "$action" --argjson payload "$payload" \
		'{schema:1, id:$id, action:$action} + $payload')" || true
}

handle_request() {
	local claimed="$1" id action payload req
	id="${2:-$(basename "$claimed" .json)}"
	req="$(cat "$claimed" 2>/dev/null)"
	rm -f "$claimed"
	if ! printf '%s' "$req" | jq -e . >/dev/null 2>&1; then
		respond "$id" "invalid" '{"ok":false,"state":"error","message":"Invalid request JSON."}'
		return 0
	fi
	action="$(printf '%s' "$req" | jq -r '.action // ""')"
	payload="$(printf '%s' "$req" | jq -c '.payload // {}')"
	log "action: $action"

	case "$action" in
		cloud_connect_start)
			local scope remote
			scope="$(printf '%s' "$payload" | jq -r '.scope // "drive.file"')"
			remote="$(printf '%s' "$payload" | jq -r '.remote // empty')"
			[ -n "$remote" ] || remote="$(cloud_remote)"
			case "$scope" in drive.file | drive) ;; *) scope="drive.file" ;; esac
			valid_remote "$remote" || {
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Invalid remote name."}'
				return 0
			}
			if remote_exists "$remote"; then
				respond "$id" "$action" '{"ok":false,"state":"already_connected","message":"This remote is already connected. Disconnect first to reconnect."}'
				return 0
			fi
			if connect_session_alive; then
				extract_auth_url >"$STATE_DIR/connect.url" 2>/dev/null || true
				respond "$id" "$action" "$(jq -n --arg url "$(cat "$STATE_DIR/connect.url" 2>/dev/null)" \
					'{ok:true,state:"pending",auth_url:(if $url == "" then null else $url end),message:"Complete the Google sign-in in your browser."}')"
				return 0
			fi
			kill_connect_session
			if ! command -v "$RCLONE_BIN" >/dev/null 2>&1 && [ ! -x "$RCLONE_BIN" ]; then
				respond "$id" "$action" '{"ok":false,"state":"error","message":"rclone binary not found on this host. Install the Dukkan payload rclone first."}'
				return 0
			fi
			: >"$STATE_DIR/connect.out"
			touch_connect_pending
			printf '%s' "$scope" >"$STATE_DIR/connect.scope"
			printf '%s' "$remote" >"$STATE_DIR/connect.remote"
			# Own Google OAuth client (DEC-184): optional per-store client in
			# callers pass from config.env only; never returned/logged. Without
			# them rclone's shared default client is used (testing-mode expiry
			# risk documented in the runbook).
			local -a client_args=()
			local cid csecret
			cid="$(google_client_id)"
			csecret="$(google_client_secret)"
			[ -n "$cid" ] && client_args+=("client_id=$cid")
			[ -n "$csecret" ] && client_args+=("client_secret=$csecret")
			setsid --wait "$RCLONE_BIN" --config "$RCLONE_CONFIG_FILE" config create \
				"$remote" drive "scope=$scope" "${client_args[@]}" >"$STATE_DIR/connect.out" 2>&1 </dev/null &
			printf '%s' "$!" >"$STATE_DIR/connect.pid"
			# Wait briefly for rclone to print the sign-in URL.
			for _ in $(seq 1 20); do
				extract_auth_url >"$STATE_DIR/connect.url" 2>/dev/null || true
				[ -s "$STATE_DIR/connect.url" ] && break
				connect_session_alive || break
				sleep 1
			done
			respond "$id" "$action" "$(jq -n --arg url "$(cat "$STATE_DIR/connect.url" 2>/dev/null)" \
				'{ok:true,state:"pending",auth_url:(if $url == "" then null else $url end),message:"Open the link, sign in with the store Google account, and wait for confirmation here."}')"
			;;
		cloud_connect_poll)
			local remote scope
			remote="$(cat "$STATE_DIR/connect.remote" 2>/dev/null || cloud_remote)"
			scope="$(cat "$STATE_DIR/connect.scope" 2>/dev/null || echo drive.file)"
			# Paste fallback completion: an authorize session may have
			# printed a token JSON; turn it into the remote config here.
			if [ -f "$STATE_DIR/connect.out" ]; then
				local token_json
				token_json="$(grep -oE '\{"access_token".*\}' "$STATE_DIR/connect.out" 2>/dev/null | tail -1)"
				if [ -n "$token_json" ] && printf '%s' "$token_json" | jq -e '.access_token' >/dev/null 2>&1; then
					local -a tok_client_args=()
					local tok_cid tok_csecret
					tok_cid="$(google_client_id)"
					tok_csecret="$(google_client_secret)"
					[ -n "$tok_cid" ] && tok_client_args+=("client_id=$tok_cid")
					[ -n "$tok_csecret" ] && tok_client_args+=("client_secret=$tok_csecret")
					timeout 25 "$RCLONE_BIN" --config "$RCLONE_CONFIG_FILE" config create "$remote" drive "token=$token_json" "scope=$scope" "${tok_client_args[@]}" >/dev/null 2>&1 || true
					: >"$STATE_DIR/connect.out"
					kill_connect_session
				fi
			fi
			check_connect_timeout
			if remote_exists "$remote"; then
				printf 'none' >"$STATE_DIR/connect.state"
				kill_connect_session
				respond "$id" "$action" '{"ok":true,"state":"connected","message":"Google Drive connected."}'
			elif connect_session_alive; then
				extract_auth_url >"$STATE_DIR/connect.url" 2>/dev/null || true
				respond "$id" "$action" "$(jq -n --arg url "$(cat "$STATE_DIR/connect.url" 2>/dev/null)" \
					'{ok:true,state:"pending",auth_url:(if $url == "" then null else $url end),message:"Waiting for Google sign-in to finish."}')"
			elif [ "$(cat "$STATE_DIR/connect.state" 2>/dev/null)" = "timeout" ]; then
				respond "$id" "$action" '{"ok":false,"state":"timeout","message":"Connection timed out. Start again."}'
			elif [ "$(cat "$STATE_DIR/connect.state" 2>/dev/null)" = "pending" ]; then
				printf 'failed' >"$STATE_DIR/connect.state"
				sanitize "$(tail -5 "$STATE_DIR/connect.out" 2>/dev/null)" >"$STATE_DIR/connect.message"
				respond "$id" "$action" "$(jq -n --arg message "$(cat "$STATE_DIR/connect.message")" \
					'{ok:false,state:"failed",message:(if $message == "" then "Connection failed. Start again." else $message end)}')"
			else
				respond "$id" "$action" '{"ok":false,"state":"none","message":"No connection attempt in progress."}'
			fi
			;;
		cloud_connect_paste)
			local pasted code fifo
			pasted="$(printf '%s' "$payload" | jq -r '.token // "" | .[0:4096]')"
			case "$pasted" in
				*code=*) code="$(printf '%s' "$pasted" | sed -n 's/.*[?&]code=\([^&[:space:]]*\).*/\1/p')" ;;
				*) code="$pasted" ;;
			esac
			[ -n "$code" ] || {
				respond "$id" "$action" '{"ok":false,"state":"error","message":"No code supplied."}'
				return 0
			}
			kill_connect_session
			fifo="$STATE_DIR/auth.stdin.fifo"
			rm -f "$fifo"
			mkfifo "$fifo" 2>/dev/null || true
			: >"$STATE_DIR/connect.out"
			touch_connect_pending
			printf '%s' "$(printf '%s' "$payload" | jq -r '.scope // "drive.file"')" >"$STATE_DIR/connect.scope"
			printf '%s' "$(printf '%s' "$payload" | jq -r '.remote // empty')" >"$STATE_DIR/connect.remote"
			[ -s "$STATE_DIR/connect.remote" ] || printf '%s' "$(cloud_remote)" >"$STATE_DIR/connect.remote"
			setsid --wait bash -c '"$1" --config "$2" authorize drive <"$3" >"$4" 2>&1' \
				_ "$RCLONE_BIN" "$RCLONE_CONFIG_FILE" "$fifo" "$STATE_DIR/connect.out" &
			printf '%s' "$!" >"$STATE_DIR/connect.pid"
			# Feed the pasted code; the fifo delivers it to rclone authorize.
			( printf '%s\n' "$code" >"$fifo" ) >/dev/null 2>&1 &
			unset pasted code
			respond "$id" "$action" '{"ok":true,"state":"pending","message":"Code received. Polling for completion."}'
			;;
		cloud_connect_token)
			local scope remote token_json err_out
			scope="$(printf '%s' "$payload" | jq -r '.scope // "drive.file"')"
			remote="$(printf '%s' "$payload" | jq -r '.remote // empty')"
			[ -n "$remote" ] || remote="$(cloud_remote)"
			case "$scope" in drive.file | drive) ;; *) scope="drive.file" ;; esac
			valid_remote "$remote" || {
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Invalid remote name."}'
				return 0
			}
			if remote_exists "$remote"; then
				respond "$id" "$action" '{"ok":false,"state":"already_connected","message":"This remote is already connected. Disconnect first to reconnect."}'
				return 0
			fi
			if ! command -v "$RCLONE_BIN" >/dev/null 2>&1 && [ ! -x "$RCLONE_BIN" ]; then
				respond "$id" "$action" '{"ok":false,"state":"error","message":"rclone binary not found on this host. Install the Dukkan payload rclone first."}'
				return 0
			fi
			# Token JSON is validated and canonicalised with jq; it is never
			# logged or returned and only lands in the host rclone config.
			token_json="$(printf '%s' "$payload" | jq -c '
				.token // ""
				| if type == "string" then (try fromjson catch empty) else empty end
				| select(type == "object")
				| select((.access_token // "") | type == "string" and length > 0)
				| select(((.refresh_token // "") | type == "string" and length > 0)
					or ((.expiry // "") | type == "string" and length > 0))
			' 2>/dev/null)"
			if [ -z "$token_json" ] || [ "${#token_json}" -gt 8192 ]; then
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Invalid Google OAuth token JSON. Paste the token object with access_token and refresh_token."}'
				return 0
			fi
			local -a token_client_args=()
			local token_cid token_csecret
			token_cid="$(google_client_id)"
			token_csecret="$(google_client_secret)"
			[ -n "$token_cid" ] && token_client_args+=("client_id=$token_cid")
			[ -n "$token_csecret" ] && token_client_args+=("client_secret=$token_csecret")
			# timeout(1) cannot exec a shell function; call the binary directly
			# so a hung rclone can never block the single-threaded agent.
			err_out="$(timeout 25 "$RCLONE_BIN" --config "$RCLONE_CONFIG_FILE" config create "$remote" drive "token=$token_json" "scope=$scope" "${token_client_args[@]}" 2>&1)"
			unset token_json
			if ! remote_exists "$remote"; then
				respond "$id" "$action" "$(jq -n --arg message "$(sanitize "$err_out")" \
					'{ok:false,state:"error",message:(if $message == "" then "Could not save the Google token." else $message end)}')"
				return 0
			fi
			err_out="$(timeout 30 "$RCLONE_BIN" --config "$RCLONE_CONFIG_FILE" lsd "${remote}:" 2>&1)"
			if [ $? -ne 0 ]; then
				rclone_cmd config delete "$remote" >/dev/null 2>&1 || true
				respond "$id" "$action" "$(jq -n --arg message "$(sanitize "$err_out")" \
					'{ok:false,state:"error",message:(if $message == "" then "The token was rejected by Google Drive." else $message end)}')"
				return 0
			fi
			printf 'none' >"$STATE_DIR/connect.state"
			kill_connect_session
			QUOTA_AT=0
			publish_status
			respond "$id" "$action" "$(jq -n \
				--arg remote "$remote" \
				'{ok:true,state:"connected",remote:$remote,message:"Google Drive connected with the OAuth token."}')"
			;;
		cloud_list_folders)
			local remote folders_json
			remote="$(cloud_remote)"
			if ! remote_exists "$remote"; then
				respond "$id" "$action" '{"ok":false,state:"error",message":"Remote is not connected yet.","folders":[]}'
				return 0
			fi
			folders_json="$(timeout 20 "$RCLONE_BIN" --config "$RCLONE_CONFIG_FILE" lsf --dirs-only --max-depth 1 "${remote}:" 2>/dev/null \
				| tr -d '\r' | sed 's:/*$::' \
				| grep -E '^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$' | head -200 \
				| jq -R . | jq -s . 2>/dev/null || true)"
			[ -n "$folders_json" ] || folders_json='[]'
			if ! printf '%s' "$folders_json" | jq -e 'type == "array"' >/dev/null 2>&1; then
				folders_json='[]'
			fi
			respond "$id" "$action" "$(jq -n --argjson folders "$folders_json" \
				'{ok:true,state:"ok",folders:$folders}')"
			;;
		cloud_disconnect)
			local remote
			remote="$(cloud_remote)"
			kill_connect_session
			printf 'none' >"$STATE_DIR/connect.state"
			if remote_exists "$remote"; then
				rclone_cmd config delete "$remote" >/dev/null 2>&1 || true
			fi
			cfg_set DUKKAN_CLOUD_ENABLED 0
			respond "$id" "$action" '{"ok":true,"state":"disconnected","message":"Google Drive disconnected and cloud sync disabled."}'
			;;
		cloud_save_settings)
			local enabled folder remote daily weekly monthly
			enabled="$(printf '%s' "$payload" | jq -r 'if .enabled == null then "" elif .enabled then "1" else "0" end')"
			folder="$(printf '%s' "$payload" | jq -r '.folder // ""')"
			remote="$(printf '%s' "$payload" | jq -r '.remote // ""')"
			daily="$(printf '%s' "$payload" | jq -r '.daily // ""')"
			weekly="$(printf '%s' "$payload" | jq -r '.weekly // ""')"
			monthly="$(printf '%s' "$payload" | jq -r '.monthly // ""')"
			if [ -n "$folder" ]; then
				valid_folder "$folder" || {
					respond "$id" "$action" '{"ok":false,"state":"error","message":"Invalid Drive folder name."}'
					return 0
				}
				cfg_set DUKKAN_CLOUD_FOLDER "$folder"
			fi
			if [ -n "$remote" ]; then
				valid_remote "$remote" || {
					respond "$id" "$action" '{"ok":false,"state":"error","message":"Invalid remote name."}'
					return 0
				}
				cfg_set DUKKAN_CLOUD_REMOTE "$remote"
			fi
			for pair in "DUKKAN_CLOUD_DAILY $daily" "DUKKAN_CLOUD_WEEKLY $weekly" "DUKKAN_CLOUD_MONTHLY $monthly"; do
				set -- $pair
				if [ -n "${2:-}" ]; then
					valid_int "$2" || {
						respond "$id" "$action" '{"ok":false,"state":"error","message":"Retention values must be whole numbers between 0 and 365."}'
						return 0
					}
					cfg_set "$1" "$2"
				fi
			done
			[ -n "$enabled" ] && cfg_set DUKKAN_CLOUD_ENABLED "$enabled"
			publish_status
			respond "$id" "$action" "$(jq -n \
				--argjson enabled "$([ "$(cfg_get DUKKAN_CLOUD_ENABLED 0)" = "1" ] && echo true || echo false)" \
				--arg remote "$(cloud_remote)" --arg folder "$(cloud_folder)" \
				--argjson daily "$(cfg_get DUKKAN_CLOUD_DAILY 7)" \
				--argjson weekly "$(cfg_get DUKKAN_CLOUD_WEEKLY 4)" \
				--argjson monthly "$(cfg_get DUKKAN_CLOUD_MONTHLY 3)" \
				'{ok:true,state:"saved",message:"Cloud settings saved.",enabled:$enabled,remote:$remote,folder:$folder,daily:$daily,weekly:$weekly,monthly:$monthly}')"
			;;
		cloud_test)
			local remote out rc
			remote="$(cloud_remote)"
			if ! remote_exists "$remote"; then
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Remote is not connected yet."}'
				return 0
			fi
			# Call the binary directly: timeout(1) cannot exec a shell function.
			out="$(timeout 30 "$RCLONE_BIN" --config "$RCLONE_CONFIG_FILE" lsd "${remote}:" 2>&1)"
			rc=$?
			if [ $rc -ne 0 ]; then
				respond "$id" "$action" "$(jq -n --arg message "$(sanitize "$out")" \
					'{ok:false,state:"error",message:(if $message == "" then "Connection test failed." else $message end)}')"
				return 0
			fi
			QUOTA_AT=0
			refresh_quota
			respond "$id" "$action" "$(jq -n \
				--argjson quota "$(printf '%s' "$QUOTA_JSON" 2>/dev/null | jq -c '{free_bytes:(.free // null), total_bytes:(.total // null), used_bytes:(.used // null)}' 2>/dev/null || echo null)" \
				'{ok:true,state:"connected",message:"Connection works.",quota:$quota}')"
			;;
		cloud_sync_now)
			if start_job cloud_sync "$CLOUD_SYNC_SCRIPT"; then
				respond "$id" "$action" '{"ok":true,"state":"running","message":"Cloud sync started."}'
			elif [ $? -eq 2 ]; then
				respond "$id" "$action" '{"ok":true,"state":"running","message":"Cloud sync is already running."}'
			else
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Cloud sync script is not available."}'
			fi
			;;
		backup_now)
			if start_job backup "$BACKUP_JOB_SCRIPT"; then
				respond "$id" "$action" '{"ok":true,"state":"running","message":"Backup started."}'
			elif [ $? -eq 2 ]; then
				respond "$id" "$action" '{"ok":true,"state":"running","message":"A backup is already running."}'
			else
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Backup script is not available."}'
			fi
			;;
		restore_test_run)
			local backup_id target_site archive
			backup_id="$(printf '%s' "$payload" | jq -r '.backup_id // ""')"
			target_site="$(printf '%s' "$payload" | jq -r '.target_site // ""')"
			valid_backup_id "$backup_id" || {
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Invalid backup ID."}'
				return 0
			}
			valid_target_site "$target_site" || {
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Invalid restore target site."}'
				return 0
			}
			archive="$BACKUP_ROOT/daily/dukkan-backup-${backup_id}.tar.age"
			[ -s "$archive" ] || {
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Backup archive is not on this host."}'
				return 0
			}
			[ -s "$AGE_PRIVATE_KEY_FILE" ] || {
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Age private key file is not on this host. Place it at the configured key path first."}'
				return 0
			}
			if start_job restore_test "$RESTORE_TEST_SCRIPT" "$archive" "$AGE_PRIVATE_KEY_FILE" "$target_site"; then
				respond "$id" "$action" '{"ok":true,"state":"running","message":"Restore test started."}'
			elif [ $? -eq 2 ]; then
				respond "$id" "$action" '{"ok":true,"state":"running","message":"A restore test is already running."}'
			else
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Restore test script is not available."}'
			fi
			;;
		restore_production_run)
			local backup_id confirm_site archive
			backup_id="$(printf '%s' "$payload" | jq -r '.backup_id // ""')"
			confirm_site="$(printf '%s' "$payload" | jq -r '.confirm_site // ""')"
			valid_backup_id "$backup_id" || {
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Invalid backup ID."}'
				return 0
			}
			[ "$confirm_site" = "${DUKKAN_SITE:-dukkan.local}" ] || {
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Type the site name to confirm production restore."}'
				return 0
			}
			archive="$BACKUP_ROOT/daily/dukkan-backup-${backup_id}.tar.age"
			[ -s "$archive" ] || {
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Backup archive is not on this host."}'
				return 0
			}
			[ -s "$AGE_PRIVATE_KEY_FILE" ] || {
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Age private key file is not on this host. Place it at the configured key path first."}'
				return 0
			}
			if start_job restore_production "$RESTORE_PRODUCTION_SCRIPT" "$archive" "$AGE_PRIVATE_KEY_FILE"; then
				respond "$id" "$action" '{"ok":true,"state":"running","message":"Production restore started. A safety backup runs first."}'
			elif [ $? -eq 2 ]; then
				respond "$id" "$action" '{"ok":true,"state":"running","message":"A production restore is already running."}'
			else
				respond "$id" "$action" '{"ok":false,"state":"error","message":"Production restore script is not available."}'
			fi
			;;
		cloud_job_poll)
			local job
			job="$(printf '%s' "$payload" | jq -r '.job // "cloud_sync"')"
			case "$job" in cloud_sync | backup | restore_test | restore_production) ;; *) job="cloud_sync" ;; esac
			check_jobs
			respond "$id" "$action" "$(jq -n --argjson job "$(job_state "$job")" \
				'{ok:true,state:$job.state,message:$job.message,started_at:$job.started_at}')"
			;;
		get_status)
			publish_status
			respond "$id" "$action" '{"ok":true,"state":"ok","message":""}'
			;;
		*)
			respond "$id" "$action" '{"ok":false,"state":"error","message":"Unknown action."}'
			;;
	esac
}

log "backup-agent started (control: $CONTROL_DIR)"
publish_status
LAST_PUBLISH=0
while true; do
	check_connect_timeout
	check_jobs
	now="$(date +%s)"
	if [ $((now - LAST_PUBLISH)) -ge 15 ]; then
		publish_status
		LAST_PUBLISH=$now
	fi
	shopt -s nullglob
	{
		for f in "$CONTROL_DIR"/requests/*.json; do
			base="$(basename "$f")"
			id="${base%.json}"
			[[ "$id" =~ ^[0-9a-f]{32}$ ]] || continue
			claimed="$CONTROL_DIR/responses/.processing-$id.json"
			if mv "$f" "$claimed" 2>/dev/null; then
				handle_request "$claimed" "$id"
				publish_status
				LAST_PUBLISH="$(date +%s)"
			fi
		done
	} 
	shopt -u nullglob
	sleep 1
done
