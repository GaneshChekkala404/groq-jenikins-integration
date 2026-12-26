#!/bin/sh
# Start the Jenkins AI incident platform services on HomeDroid/Alpine.
# Run from any directory: ./start_all.sh
set -eu
umask 077

PROJECT_DIR=${PROJECT_DIR:-$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)}
PROJECT_DIR=$(CDPATH= cd -- "$PROJECT_DIR" && pwd -P)
PYTHON="${PYTHON:-$PROJECT_DIR/venv/bin/python}"
RUNTIME_DIR="$PROJECT_DIR"
SECRETS_DIR="$PROJECT_DIR/secrets"
API_PID_FILE="$RUNTIME_DIR/incident_service.pid"
MONITOR_PID_FILE="$RUNTIME_DIR/monitor.pid"
SLACK_PID_FILE="$RUNTIME_DIR/slack_bot.pid"
API_LOG="$RUNTIME_DIR/incident_service.log"
MONITOR_LOG="$RUNTIME_DIR/monitor.log"
SLACK_LOG="$RUNTIME_DIR/slack_bot.log"
API_URL="http://127.0.0.1:8090"
HEALTH_URL="$API_URL/health"

info() { printf '%s\n' "[start_all] $*"; }
fail() { printf '%s\n' "[start_all] ERROR: $*" >&2; exit 1; }

[ -d "$PROJECT_DIR" ] || fail "Project directory does not exist: $PROJECT_DIR"
[ -x "$PYTHON" ] || fail "Virtualenv Python not found or not executable: $PYTHON"
[ -f "$PROJECT_DIR/settings.py" ] || fail "settings.py is missing from $PROJECT_DIR"
[ -f "$PROJECT_DIR/incident_service.py" ] || fail "incident_service.py is missing"
[ -f "$PROJECT_DIR/monitor.py" ] || fail "monitor.py is missing"
[ -f "$PROJECT_DIR/slack_bot.py" ] || fail "slack_bot.py is missing"
[ -f "$SECRETS_DIR/jenkins.env" ] || fail "Missing $SECRETS_DIR/jenkins.env"
[ -f "$SECRETS_DIR/groq.env" ] || fail "Missing $SECRETS_DIR/groq.env"
[ -f "$SECRETS_DIR/slack.env" ] || fail "Missing $SECRETS_DIR/slack.env"

mkdir -p "$RUNTIME_DIR"
touch "$API_LOG" "$MONITOR_LOG" "$SLACK_LOG"
chmod 600 "$API_LOG" "$MONITOR_LOG" "$SLACK_LOG"

# Validate dependencies and required configuration without printing secret values.
(
  cd "$PROJECT_DIR"
  "$PYTHON" - <<'PY'
import os
import sys
from pathlib import Path
from settings import jenkins_credentials, load_project_environment

load_project_environment()
jenkins_credentials()
if not os.getenv("GROQ_API_KEY", "").strip():
    raise SystemExit("GROQ_API_KEY is missing from the loaded environment.")
for name in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_SIGNING_SECRET", "JENKINS_USER"):
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(f"{name} is missing from the loaded environment.")
try:
    import httpx, fastapi, uvicorn, slack_bolt, slack_sdk
except ImportError as exc:
    raise SystemExit(f"Python dependency missing: {exc.name}") from exc
print("Configuration and Python dependencies validated.")
PY
) || fail "Preflight validation failed. No services were started."

# Confirm a PID file still refers to the expected process, not a reused PID.
pid_is_expected() {
  pid=$1
  marker=$2
  [ -r "/proc/$pid/cmdline" ] || return 1
  [ -r "/proc/$pid/cwd" ] || return 1
  process_cwd=$(readlink "/proc/$pid/cwd" 2>/dev/null || true)
  [ "$process_cwd" = "$PROJECT_DIR" ] || return 1
  command_line=$(tr '\000' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)
  case "$command_line" in
    *"$marker"*) return 0 ;;
    *) return 1 ;;
  esac
}

# Also find services started manually without a PID file.
find_process() {
  marker=$1
  for proc_dir in /proc/[0-9]*; do
    [ -d "$proc_dir" ] || continue
    pid=${proc_dir##*/}
    [ "$pid" != "$$" ] || continue
    if pid_is_expected "$pid" "$marker"; then
      printf '%s\n' "$pid"
      return 0
    fi
  done
  return 1
}

get_running_pid() {
  pid_file=$1
  marker=$2
  if [ -f "$pid_file" ]; then
    recorded_pid=$(cat "$pid_file" 2>/dev/null || true)
    case "$recorded_pid" in
      ''|*[!0-9]*) ;;
      *)
        if pid_is_expected "$recorded_pid" "$marker"; then
          printf '%s\n' "$recorded_pid"
          return 0
        fi
        ;;
    esac
  fi
  find_process "$marker"
}

start_process() {
  name=$1
  pid_file=$2
  log_file=$3
  marker=$4
  shift 4

  if existing_pid=$(get_running_pid "$pid_file" "$marker"); then
    printf '%s\n' "$existing_pid" > "$pid_file"
    info "$name is already running (PID $existing_pid); leaving it untouched."
    return 0
  fi

  info "Starting $name..."
  (
    cd "$PROJECT_DIR"
    INCIDENT_API="$API_URL" PYTHONUNBUFFERED=1 nohup "$PYTHON" "$@" >> "$log_file" 2>&1 </dev/null &
    child_pid=$!
    printf '%s\n' "$child_pid" > "$pid_file"
  )

  # Allow imports/configuration and immediate startup errors to surface.
  sleep 2
  started_pid=$(cat "$pid_file" 2>/dev/null || true)
  if ! pid_is_expected "$started_pid" "$marker"; then
    rm -f "$pid_file"
    info "$name failed to remain running. Recent log output:"
    tail -40 "$log_file" 2>/dev/null || true
    fail "$name did not start."
  fi
  chmod 600 "$pid_file"
  info "$name started (PID $started_pid)."
}

# The API must be ready before the monitor and Slack bot are started.
if "$PYTHON" - "$HEALTH_URL" <<'PY'
import json, sys, urllib.request
try:
    with urllib.request.urlopen(sys.argv[1], timeout=2) as response:
        payload = json.loads(response.read().decode("utf-8"))
        raise SystemExit(0 if response.status == 200 and
                         payload.get("service") == "jenkins-ai-incident-service"
                         else 1)
except Exception:
    raise SystemExit(1)
PY
then
  info "Incident API is already healthy at $API_URL."
  if api_pid=$(get_running_pid "$API_PID_FILE" "incident_service:app"); then
    printf '%s\\n' "$api_pid" > "$API_PID_FILE"
    chmod 600 "$API_PID_FILE"
  fi
else
  # If the port is occupied by another application, fail rather than overwrite it.
  if "$PYTHON" - "$HEALTH_URL" <<'PY'
import socket, sys
from urllib.parse import urlparse
u = urlparse(sys.argv[1])
host = u.hostname or "127.0.0.1"
port = u.port or (443 if u.scheme == "https" else 80)
s = socket.socket()
try:
    s.settimeout(1)
    raise SystemExit(0 if s.connect_ex((host, port)) == 0 else 1)
finally:
    s.close()
PY
  then
    fail "Port for $API_URL is occupied, but it is not the expected Jenkins AI incident API."
  fi

  start_process "Incident API" "$API_PID_FILE" "$API_LOG" "incident_service:app" \
    -m uvicorn incident_service:app --host 127.0.0.1 --port 8090 --workers 1

  info "Waiting for the incident API health endpoint..."
  "$PYTHON" - "$HEALTH_URL" <<'PY'
import json, sys, time, urllib.request
url = sys.argv[1]
last_error = None
for _ in range(20):
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
            if response.status == 200 and payload.get("service") == "jenkins-ai-incident-service":
                print("Incident API health check passed.")
                raise SystemExit(0)
            last_error = RuntimeError("Unexpected health response")
    except Exception as exc:
        last_error = exc
    time.sleep(1)
raise SystemExit(f"Incident API health check failed: {type(last_error).__name__}")
PY
fi

start_process "Jenkins AI monitor" "$MONITOR_PID_FILE" "$MONITOR_LOG" "monitor.py" -u "$PROJECT_DIR/monitor.py"
start_process "Combined Slack bot" "$SLACK_PID_FILE" "$SLACK_LOG" "slack_bot.py" -u "$PROJECT_DIR/slack_bot.py"

info "Startup complete. Current service status:"
for entry in "Incident API:$API_PID_FILE:incident_service:app" \
             "Jenkins AI monitor:$MONITOR_PID_FILE:monitor.py" \
             "Combined Slack bot:$SLACK_PID_FILE:slack_bot.py"; do
  name=${entry%%:*}
  rest=${entry#*:}
  pid_file=${rest%%:*}
  marker=${rest#*:}
  pid=$(cat "$pid_file" 2>/dev/null || true)
  if pid_is_expected "$pid" "$marker"; then
    printf '  RUNNING  %-22s PID %s\n' "$name" "$pid"
  else
    printf '  NOT VERIFIED  %s\n' "$name"
  fi
done
info "Logs: $API_LOG | $MONITOR_LOG | $SLACK_LOG"
info "Slack Socket Mode connectivity is not proven by process status; inspect slack_bot.log for connection confirmation."
