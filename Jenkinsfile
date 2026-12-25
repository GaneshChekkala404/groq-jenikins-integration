pipeline {
    agent any

    parameters {
        booleanParam(
            name: 'DEPLOY_SLACK_BOT',
            defaultValue: false,
            description: 'Deploy and restart the combined Slack bot on the HomeDroid Jenkins host.'
        )
        booleanParam(
            name: 'DIAGNOSE_SLACK_BOT',
            defaultValue: false,
            description: 'Inspect Slack bot process state and recent application logs without printing secrets.'
        )
        booleanParam(
            name: 'PREFLIGHT_AI_SERVICES',
            defaultValue: false,
            description: 'Run read-only checks of HomeDroid AI runtime, secrets presence, Jenkins jobs, Slack bot compatibility, and API port.'
        )
        booleanParam(
            name: 'DEPLOY_AI_SERVICES',
            defaultValue: false,
            description: 'Deploy the Groq failure monitor and local incident API without restarting the Slack bot.'
        )
    }

    options {
        timestamps()
        timeout(time: 15, unit: 'MINUTES')
        disableConcurrentBuilds()
        skipDefaultCheckout(true)
    }

    stages {
        stage('Checkout') {
            steps {
                checkout scm
            }
        }

        stage('Repository metadata') {
            steps {
                sh '''
                    set -eu
                    REPOSITORY_URL="$(git config --get remote.origin.url || true)"
                    COMMIT_SHA="$(git rev-parse HEAD)"
                    CHECKED_OUT_BRANCH="${BRANCH_NAME:-}"
                    if [ -z "$CHECKED_OUT_BRANCH" ]; then
                        CHECKED_OUT_BRANCH="$(git for-each-ref --format='%(refname:short)' --points-at "$COMMIT_SHA" refs/remotes/origin | sed 's#^origin/##' | head -1)"
                    fi
                    if [ -z "$CHECKED_OUT_BRANCH" ]; then
                        CHECKED_OUT_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
                    fi
                    echo "Repository: ${REPOSITORY_URL:-unknown}"
                    echo "Branch: ${CHECKED_OUT_BRANCH:-unknown}"
                    echo "Commit: $COMMIT_SHA"
                    echo "Workspace: $PWD"
                '''
            }
        }

        stage('Validate runtime') {
            steps {
                sh '''
                    set -eu
                    VENV_PYTHON="/mnt/homedroid/jenkins-ai/venv/bin/python"
                    [ -x "$VENV_PYTHON" ] || {
                        echo "ERROR: Existing HomeDroid virtualenv is unavailable."
                        exit 1
                    }
                    "$VENV_PYTHON" --version
                    "$VENV_PYTHON" -c 'import httpx, fastapi, uvicorn, slack_sdk, slack_bolt'
                    echo "Existing runtime and required Python dependencies are available."
                '''
            }
        }

        stage('Python syntax validation') {
            steps {
                sh '''
                    set -eu
                    VENV_PYTHON="/mnt/homedroid/jenkins-ai/venv/bin/python"
                    find . -type f -name '*.py' ! -path './.git/*' ! -path './.ci-venv/*' ! -path './.venv/*' ! -path './venv/*' ! -path '*/__pycache__/*' -print0 | xargs -0 -r "$VENV_PYTHON" -m py_compile
                    echo "Python syntax validation passed."
                '''
            }
        }

        stage('Unit tests') {
            steps {
                sh '''
                    set -eu
                    VENV_PYTHON="/mnt/homedroid/jenkins-ai/venv/bin/python"
                    if [ -d tests ]; then
                        "$VENV_PYTHON" -m unittest discover -s tests -p 'test_*.py' -v
                    else
                        echo "No tests/ directory found; unit tests skipped."
                    fi
                '''
            }
        }

        stage('AI services preflight') {
            when {
                expression { return params.PREFLIGHT_AI_SERVICES }
            }
            steps {
                sh '''
                    set -eu
                    TARGET_DIR="/mnt/homedroid/jenkins-ai"
                    VENV_PYTHON="$TARGET_DIR/venv/bin/python"

                    [ -d "$TARGET_DIR" ] || { echo "ERROR: HomeDroid project directory is unavailable."; exit 1; }
                    [ -x "$VENV_PYTHON" ] || { echo "ERROR: Existing HomeDroid virtualenv is unavailable."; exit 1; }
                    [ -f "$TARGET_DIR/secrets/jenkins.env" ] || { echo "ERROR: secrets/jenkins.env is missing."; exit 1; }
                    [ -f "$TARGET_DIR/secrets/groq.env" ] || { echo "ERROR: secrets/groq.env is missing."; exit 1; }
                    [ -f "$TARGET_DIR/secrets/slack.env" ] || { echo "ERROR: secrets/slack.env is missing."; exit 1; }

                    cd "$TARGET_DIR"
                    "$VENV_PYTHON" - <<'PY'
import os
import socket
import stat
from pathlib import Path
from urllib.parse import quote

import httpx

target = Path("/mnt/homedroid/jenkins-ai")
secrets = target / "secrets"

# Preflight runs against the deployed environment, not the source checkout.
# Load its secret files directly so this check does not depend on settings.py
# already being deployed.
for filename in ("jenkins.env", "groq.env", "slack.env"):
    env_file = secrets / filename
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

def csv_env(name, default=""):
    return {item.strip() for item in os.getenv(name, default).split(",") if item.strip()}

def jenkins_credentials():
    base_url = os.getenv("JENKINS_URL", "").strip().rstrip("/")
    user = os.getenv("JENKINS_USER", "").strip()
    token = (os.getenv("JENKINS_API_TOKEN") or os.getenv("JENKINS_TOKEN") or "").strip()
    if not base_url or not user or not token:
        raise RuntimeError("Jenkins URL, username, or API token is missing.")
    if not base_url.startswith(("http://", "https://")):
        raise RuntimeError("JENKINS_URL must start with http:// or https://")
    return base_url, user, token
required = {
    "JENKINS_URL": os.getenv("JENKINS_URL", "").strip(),
    "JENKINS_USER": os.getenv("JENKINS_USER", "").strip(),
    "JENKINS_API_TOKEN/JENKINS_TOKEN": (
        os.getenv("JENKINS_API_TOKEN") or os.getenv("JENKINS_TOKEN") or ""
    ).strip(),
    "GROQ_API_KEY": os.getenv("GROQ_API_KEY", "").strip(),
    "SLACK_BOT_TOKEN": os.getenv("SLACK_BOT_TOKEN", "").strip(),
    "SLACK_CHANNEL_ID": os.getenv("SLACK_CHANNEL_ID", "").strip(),
    "SLACK_APP_TOKEN": os.getenv("SLACK_APP_TOKEN", "").strip(),
    "SLACK_ALLOWED_USER_IDS": os.getenv("SLACK_ALLOWED_USER_IDS", "").strip(),
}
failed = False
print("=== Required configuration presence (values are never displayed) ===")
for name, value in required.items():
    ok = bool(value)
    print(f"{'OK' if ok else 'MISSING'}: {name}")
    failed = failed or not ok

print("\\n=== Secrets file permissions ===")
for path in (secrets, secrets / "jenkins.env", secrets / "groq.env", secrets / "slack.env"):
    mode = stat.S_IMODE(path.stat().st_mode)
    expected = 0o700 if path.is_dir() else 0o600
    ok = (mode & 0o077) == 0
    print(f"{'OK' if ok else 'WARNING'}: {path.name} mode={mode:04o} (recommended {expected:04o})")
    if not ok:
        failed = True

print("\\n=== Python runtime dependencies ===")
try:
    import fastapi, uvicorn, slack_bolt, slack_sdk
    print("OK: fastapi, uvicorn, slack_bolt, slack_sdk, httpx")
except ImportError as exc:
    print(f"FAIL: missing Python dependency ({type(exc).__name__})")
    failed = True

print("\\n=== Jenkins connectivity and monitored jobs ===")
try:
    base_url, user, token = jenkins_credentials()
    jobs = sorted(csv_env(
        "JENKINS_MONITOR_JOBS",
        "groq-jenkins-integration,ai-failure-analysis-remediation",
    ))
    if not jobs:
        raise RuntimeError("JENKINS_MONITOR_JOBS resolves to an empty list.")
    with httpx.Client(auth=(user, token), timeout=10) as client:
        for job in jobs:
            path = "/job/" + "/job/".join(quote(part, safe="") for part in job.split("/") if part)
            response = client.get(f"{base_url}{path}/api/json", params={"tree": "name"})
            if response.status_code == 200:
                print(f"OK: Jenkins job exists: {job}")
            else:
                print(f"FAIL: Jenkins job check failed for {job} (HTTP {response.status_code})")
                failed = True
except Exception as exc:
    print(f"FAIL: Jenkins check ({type(exc).__name__})")
    failed = True

retry_jobs = sorted(csv_env("JENKINS_RETRY_ALLOWED_JOBS"))
print("\\n=== Retry safety configuration ===")
if retry_jobs:
    print("WARNING: Retry allowlist is not empty: " + ", ".join(retry_jobs))
    print("Review these jobs before deployment; this preflight does not trigger retries.")
else:
    print("OK: Retry allowlist is empty; retry automation remains disabled.")

print("\\n=== Existing Slack bot approval compatibility ===")
bot_path = target / "slack_bot.py"
if bot_path.is_file():
    bot_source = bot_path.read_text(encoding="utf-8", errors="replace")
    has_approve = '@app.action("approve_incident")' in bot_source
    has_reject = '@app.action("reject_incident")' in bot_source
    print(f"{'OK' if has_approve else 'MISSING'}: approve_incident handler")
    print(f"{'OK' if has_reject else 'MISSING'}: reject_incident handler")
    if not (has_approve and has_reject):
        print("WARNING: Slack approval buttons will not work until the compatible bot is deployed.")
else:
    print("WARNING: deployed slack_bot.py was not found; approval compatibility is unverified.")

print("\\n=== Incident API port ===")
with socket.socket() as sock:
    occupied = sock.connect_ex(("127.0.0.1", 8090)) == 0
if not occupied:
    print("OK: 127.0.0.1:8090 is available.")
else:
    try:
        response = httpx.get("http://127.0.0.1:8090/health", timeout=3)
        payload = response.json()
        if response.status_code == 200 and payload.get("service") == "jenkins-ai-incident-service":
            print("OK: expected Jenkins AI incident API is already listening on port 8090.")
        else:
            print("FAIL: port 8090 is occupied by an unexpected service.")
            failed = True
    except Exception as exc:
        print(f"FAIL: port 8090 is occupied but health check failed ({type(exc).__name__}).")
        failed = True

if failed:
    raise SystemExit("Preflight failed. No files or processes were changed.")
print("\\nPREFLIGHT PASSED. This stage made no changes and started no services.")
PY
                '''
            }
        }

        stage('Diagnose Slack bot') {
            when {
                expression { return params.DIAGNOSE_SLACK_BOT }
            }
            steps {
                sh '''
                    set -eu
                    TARGET_DIR="/mnt/homedroid/jenkins-ai"
                    PID_FILE="$TARGET_DIR/slack_bot.pid"
                    LOG_FILE="$TARGET_DIR/slack_bot.log"

                    [ -d "$TARGET_DIR" ] || { echo "ERROR: HomeDroid project directory is unavailable."; exit 1; }

                    echo "=== Slack bot process status ==="
                    if [ -f "$PID_FILE" ]; then
                        BOT_PID="$(cat "$PID_FILE")"
                        echo "Recorded PID: $BOT_PID"
                        if [ -r "/proc/$BOT_PID/status" ]; then
                            grep -E '^(Name|State|Pid|PPid):' "/proc/$BOT_PID/status" || true
                            echo "Command line:"
                            echo "Process command line intentionally not displayed."
                            echo
                        else
                            echo "Recorded process is not present in /proc."
                        fi
                    else
                        echo "PID file does not exist."
                    fi

                    echo
                    echo "=== Recent Slack bot application log (last 100 lines) ==="
                    if [ -f "$LOG_FILE" ]; then
                        tail -100 "$LOG_FILE"
                    else
                        echo "Slack bot log file does not exist."
                    fi
                '''
            }
        }

        stage('Deploy AI services') {
            when {
                expression { return params.DEPLOY_AI_SERVICES }
            }
            steps {
                sh '''
                    set -eu

                    TARGET_DIR="/mnt/homedroid/jenkins-ai"
                    VENV_PYTHON="$TARGET_DIR/venv/bin/python"
                    SOURCE_DIR="$WORKSPACE"
                    SERVICE_PID="$TARGET_DIR/incident_service.pid"
                    MONITOR_PID="$TARGET_DIR/monitor.pid"
                    SERVICE_LOG="$TARGET_DIR/incident_service.log"
                    MONITOR_LOG="$TARGET_DIR/monitor.log"

                    echo "Checking AI service deployment prerequisites..."
                    [ -d "$TARGET_DIR" ] || { echo "ERROR: HomeDroid project directory is unavailable."; exit 1; }
                    [ -x "$VENV_PYTHON" ] || { echo "ERROR: Existing virtualenv Python not found."; exit 1; }
                    [ -f "$TARGET_DIR/secrets/jenkins.env" ] || { echo "ERROR: Jenkins secrets file is missing."; exit 1; }
                    [ -f "$TARGET_DIR/secrets/groq.env" ] || { echo "ERROR: Groq secrets file is missing."; exit 1; }
                    [ -f "$TARGET_DIR/secrets/slack.env" ] || { echo "ERROR: Slack secrets file is missing."; exit 1; }

                    for FILE in settings.py ai_analyzer.py retry_policy.py monitor.py incident_service.py; do
                        [ -f "$SOURCE_DIR/$FILE" ] || { echo "ERROR: Required source file missing: $FILE"; exit 1; }
                    done

                    "$VENV_PYTHON" -c 'import httpx, fastapi, uvicorn, slack_sdk' || {
                        echo "ERROR: AI service dependencies are missing from the HomeDroid virtualenv."
                        exit 1
                    }

                    echo "Backing up and installing AI service modules..."
                    for FILE in settings.py ai_analyzer.py retry_policy.py monitor.py incident_service.py; do
                        if [ -f "$TARGET_DIR/$FILE" ]; then
                            cp "$TARGET_DIR/$FILE" "$TARGET_DIR/$FILE.pre-ai-deploy.$BUILD_NUMBER"
                            chmod 600 "$TARGET_DIR/$FILE.pre-ai-deploy.$BUILD_NUMBER"
                        fi
                        cp "$SOURCE_DIR/$FILE" "$TARGET_DIR/$FILE.new"
                        chmod 600 "$TARGET_DIR/$FILE.new"
                        mv "$TARGET_DIR/$FILE.new" "$TARGET_DIR/$FILE"
                    done

                    echo "Stopping previous AI service processes, if present..."
                    "$VENV_PYTHON" - "$TARGET_DIR" <<'PY'
import os
import signal
import sys
import time

target_dir = os.path.realpath(sys.argv[1])
current = os.getpid()
ancestors = {current}
parent = os.getppid()
while parent > 1 and parent not in ancestors:
    ancestors.add(parent)
    try:
        with open(f"/proc/{parent}/stat", encoding="utf-8") as handle:
            parent = int(handle.read().split(") ", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        break

matches = []
for entry in os.listdir("/proc"):
    if not entry.isdigit():
        continue
    pid = int(entry)
    if pid in ancestors or pid == current:
        continue
    try:
        raw = open(f"/proc/{pid}/cmdline", "rb").read()
        args = [part.decode(errors="replace") for part in raw.split(bytes([0])) if part]
        command = " ".join(args)
        cwd = os.path.realpath(os.readlink(f"/proc/{pid}/cwd"))
        is_project_process = cwd == target_dir or target_dir in command
        is_monitor = any(arg == "monitor.py" or arg.endswith("/monitor.py") for arg in args)
        is_api = any(
            arg == "incident_service:app" or arg.endswith("/incident_service.py")
            for arg in args
        )
        if is_project_process and (is_monitor or is_api):
            matches.append(pid)
    except (OSError, ProcessLookupError):
        continue

for pid in matches:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass

deadline = time.time() + 8
while matches and time.time() < deadline:
    alive = []
    for pid in matches:
        try:
            os.kill(pid, 0)
            alive.append(pid)
        except ProcessLookupError:
            pass
    matches = alive
    time.sleep(0.25)

for pid in matches:
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
print("Previous AI service processes stopped, if present.")
PY

                    echo "Starting local incident API on 127.0.0.1:8090..."
                    cd "$TARGET_DIR"
                    JENKINS_NODE_COOKIE=dontKillMe PYTHONUNBUFFERED=1 nohup "$VENV_PYTHON" -m uvicorn incident_service:app --host 127.0.0.1 --port 8090 --workers 1 >> "$SERVICE_LOG" 2>&1 </dev/null &
                    SERVICE_PROCESS_PID=$!
                    echo "$SERVICE_PROCESS_PID" > "$SERVICE_PID"
                    chmod 600 "$SERVICE_PID" "$SERVICE_LOG"

                    echo "Waiting for incident API health check..."
                    "$VENV_PYTHON" - <<'PY'
import time
import urllib.request

url = "http://127.0.0.1:8090/health"
last_error = None
for _ in range(15):
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            if response.status == 200:
                import json
                payload = json.loads(response.read().decode("utf-8"))
                if payload.get("service") != "jenkins-ai-incident-service":
                    raise RuntimeError("An unexpected process is listening on the incident API port.")
                print("Incident API health check passed.")
                break
    except Exception as exc:
        last_error = exc
        time.sleep(1)
else:
    raise SystemExit(f"Incident API failed health check: {type(last_error).__name__}")
PY

                    if ! kill -0 "$SERVICE_PROCESS_PID" 2>/dev/null; then
                        echo "ERROR: Incident API process is not running."
                        tail -80 "$SERVICE_LOG" || true
                        exit 1
                    fi

                    echo "Starting Jenkins AI monitor..."
                    INCIDENT_API=http://127.0.0.1:8090 JENKINS_NODE_COOKIE=dontKillMe PYTHONUNBUFFERED=1 nohup "$VENV_PYTHON" -u "$TARGET_DIR/monitor.py" >> "$MONITOR_LOG" 2>&1 </dev/null &
                    MONITOR_PROCESS_PID=$!
                    echo "$MONITOR_PROCESS_PID" > "$MONITOR_PID"
                    chmod 600 "$MONITOR_PID" "$MONITOR_LOG"
                    sleep 3

                    if ! kill -0 "$MONITOR_PROCESS_PID" 2>/dev/null; then
                        echo "ERROR: Jenkins AI monitor exited during startup. Recent log:"
                        tail -80 "$MONITOR_LOG" || true
                        exit 1
                    fi

                    echo "Incident API PID: $SERVICE_PROCESS_PID"
                    echo "Jenkins AI monitor PID: $MONITOR_PROCESS_PID"
                    echo "AI services deployed. Check /health and monitor.log for runtime status."
                '''
            }
        }



        stage('Deploy Slack bot') {
            when {
                expression { return params.DEPLOY_SLACK_BOT }
            }
            steps {
                sh '''
                    set -eu

                    TARGET_DIR="/mnt/homedroid/jenkins-ai"
                    VENV_PYTHON="$TARGET_DIR/venv/bin/python"
                    TARGET_SCRIPT="$TARGET_DIR/slack_bot.py"
                    SOURCE_SCRIPT="$WORKSPACE/slack_bot.py"
                    PID_FILE="$TARGET_DIR/slack_bot.pid"
                    LOG_FILE="$TARGET_DIR/slack_bot.log"
                    BACKUP_FILE="$TARGET_DIR/slack_bot.py.predeploy.$BUILD_NUMBER"

                    echo "Checking deployment target and runtime..."
                    [ -d "$TARGET_DIR" ] || { echo "ERROR: HomeDroid project directory is not available to this Jenkins agent."; exit 1; }
                    [ -x "$VENV_PYTHON" ] || { echo "ERROR: Existing virtualenv Python not found: $VENV_PYTHON"; exit 1; }
                    [ -f "$TARGET_DIR/secrets/slack.env" ] || { echo "ERROR: Slack secrets file is missing."; exit 1; }
                    [ -f "$TARGET_DIR/secrets/jenkins.env" ] || { echo "ERROR: Jenkins secrets file is missing."; exit 1; }
                    [ -f "$SOURCE_SCRIPT" ] || { echo "ERROR: slack_bot.py is missing from the checked-out repository."; exit 1; }

                    echo "Checking Python dependencies..."
                    "$VENV_PYTHON" -c 'import httpx, slack_bolt' || {
                        echo "ERROR: Slack bot dependencies are missing from the existing virtualenv."
                        exit 1
                    }

                    if [ -f "$TARGET_SCRIPT" ]; then
                        cp "$TARGET_SCRIPT" "$BACKUP_FILE"
                        chmod 600 "$BACKUP_FILE"
                        echo "Existing bot backed up to $BACKUP_FILE"
                    fi

                    echo "Installing new bot file..."
                    cp "$SOURCE_SCRIPT" "$TARGET_SCRIPT.new"
                    chmod 600 "$TARGET_SCRIPT.new"
                    mv "$TARGET_SCRIPT.new" "$TARGET_SCRIPT"

                    echo "Stopping prior bot process, if present..."
                    "$VENV_PYTHON" - "$TARGET_SCRIPT" <<'PY'
import os
import signal
import sys
import time

target = os.path.realpath(sys.argv[1])
current = os.getpid()
ancestors = {current}
parent = os.getppid()
while parent > 1 and parent not in ancestors:
    ancestors.add(parent)
    try:
        with open(f"/proc/{parent}/stat", encoding="utf-8") as handle:
            parent = int(handle.read().split(") ", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        break

matches = []
for entry in os.listdir("/proc"):
    if not entry.isdigit():
        continue
    pid = int(entry)
    if pid in ancestors or pid == current:
        continue
    try:
        raw = open(f"/proc/{pid}/cmdline", "rb").read()
        args = [part.decode(errors="replace") for part in raw.split(bytes([0])) if part]
        cwd = os.readlink(f"/proc/{pid}/cwd")
        if any(
            (os.path.realpath(arg) if os.path.isabs(arg) else os.path.realpath(os.path.join(cwd, arg))) == target
            for arg in args
        ):
            matches.append(pid)
    except (OSError, ProcessLookupError):
        continue

for pid in matches:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass

deadline = time.time() + 8
while matches and time.time() < deadline:
    alive = []
    for pid in matches:
        try:
            os.kill(pid, 0)
            alive.append(pid)
        except ProcessLookupError:
            pass
    matches = alive
    time.sleep(0.25)

for pid in matches:
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
print("Stopped prior bot process(es), if any.")
PY

                    echo "Starting updated Slack bot..."
                    cd "$TARGET_DIR"
                    # Preserve this long-running child across Jenkins Pipeline cleanup.
                    # JENKINS_NODE_COOKIE is the Pipeline-specific process-tree-killer exemption.
                    INCIDENT_API=http://127.0.0.1:8090 JENKINS_NODE_COOKIE=dontKillMe PYTHONUNBUFFERED=1 nohup "$VENV_PYTHON" -u "$TARGET_SCRIPT" >> "$LOG_FILE" 2>&1 </dev/null &
                    BOT_PID=$!
                    echo "$BOT_PID" > "$PID_FILE"
                    chmod 600 "$PID_FILE" "$LOG_FILE"

                    sleep 3
                    if ! kill -0 "$BOT_PID" 2>/dev/null; then
                        echo "ERROR: Slack bot exited during startup. Recent log:"
                        tail -80 "$LOG_FILE" || true
                        if [ -f "$BACKUP_FILE" ]; then
                            cp "$BACKUP_FILE" "$TARGET_SCRIPT"
                            echo "Previous bot file restored. Automatic process rollback was not attempted."
                        fi
                        exit 1
                    fi

                    echo "Slack bot process started with PID $BOT_PID"
                    echo "Deployment completed. Use Slack commands for end-to-end verification."
                '''
            }
        }
    }

    post {
        always {
            echo "Build result: ${currentBuild.currentResult}"
            echo "Build number: ${env.BUILD_NUMBER}"
            echo "Build URL: ${env.BUILD_URL}"
        }
    }
}
