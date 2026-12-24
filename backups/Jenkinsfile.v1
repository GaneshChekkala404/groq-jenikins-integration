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

        stage('Export existing AI source for review') {
            steps {
                sh '''
                    set -eu
                    SOURCE_DIR="/mnt/homedroid/jenkins-ai"
                    EXPORT_DIR="$WORKSPACE/recovered-source"
                    mkdir -p "$EXPORT_DIR"

                    # Export only the two requested Python source files.
                    # Never copy secrets, environment files, databases, logs, or tokens.
                    for FILE in monitor.py incident_service.py; do
                        if [ -f "$SOURCE_DIR/$FILE" ]; then
                            cp "$SOURCE_DIR/$FILE" "$EXPORT_DIR/$FILE"
                            chmod 600 "$EXPORT_DIR/$FILE"
                            echo "Collected $FILE"
                        else
                            echo "Not found: $FILE"
                        fi
                    done

                    echo "Source files collected:"
                    for FILE in "$EXPORT_DIR"/*.py; do
                        [ -f "$FILE" ] || continue
                        wc -c "$FILE"
                    done
                '''
                archiveArtifacts artifacts: 'recovered-source/*.py', allowEmptyArchive: true, fingerprint: true
            }
        }

        stage('Repository validation') {
            steps {
                sh '''
                    set -eu
                    echo "Repository: ${GIT_URL:-unknown}"
                    echo "Branch: ${BRANCH_NAME:-unknown}"
                    echo "Commit: ${GIT_COMMIT:-unknown}"
                    echo "Workspace: $PWD"
                    echo
                    echo "Project files:"
                    find . -type f ! -path './.git/*' ! -path './.venv/*' ! -path './.ci-venv/*' ! -path './venv/*' | sort | head -200
                '''
            }
        }

        stage('Python toolchain') {
            steps {
                sh '''
                    set -eu
                    if ! command -v python3 >/dev/null 2>&1; then
                        echo "ERROR: python3 is required on the Jenkins agent."
                        exit 1
                    fi
                    python3 --version
                    python3 -m pip --version || true
                '''
            }
        }

        stage('Install CI dependencies') {
            steps {
                sh '''
                    set -eu
                    python3 -m venv .ci-venv
                    .ci-venv/bin/python -m pip install --disable-pip-version-check --quiet -r requirements.txt
                    .ci-venv/bin/python -c 'import httpx, fastapi, uvicorn, slack_sdk'
                    echo "CI dependencies installed and importable."
                '''
            }
        }

        stage('Python syntax validation') {
            steps {
                sh '''
                    set -eu
                    find . -type f -name '*.py' ! -path './.git/*' ! -path './.ci-venv/*' ! -path './.venv/*' ! -path './venv/*' ! -path '*/__pycache__/*' -print0 | xargs -0 -r python3 -m py_compile
                    if [ -d tests ]; then
                        for TEST_FILE in tests/test_*.py; do
                            [ -f "$TEST_FILE" ] && python3 -m py_compile "$TEST_FILE"
                        done
                    fi
                    echo "Python syntax validation passed."
                '''
            }
        }

        stage('Unit tests') {
            steps {
                sh '''
                    set -eu
                    if [ -d tests ]; then
                        .ci-venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
                    else
                        echo "No tests/ directory found yet; unit tests skipped."
                    fi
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
        if (
            target_dir in command
            and ("monitor.py" in command or "incident_service:app" in command or "incident_service.py" in command)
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
print("Previous AI service processes stopped, if present.")
PY

                    echo "Starting local incident API on 127.0.0.1:8000..."
                    cd "$TARGET_DIR"
                    JENKINS_NODE_COOKIE=dontKillMe PYTHONUNBUFFERED=1 nohup "$VENV_PYTHON" -m uvicorn incident_service:app --host 127.0.0.1 --port 8000 --workers 1 >> "$SERVICE_LOG" 2>&1 </dev/null &
                    SERVICE_PROCESS_PID=$!
                    echo "$SERVICE_PROCESS_PID" > "$SERVICE_PID"
                    chmod 600 "$SERVICE_PID" "$SERVICE_LOG"

                    echo "Waiting for incident API health check..."
                    "$VENV_PYTHON" - <<'PY'
import time
import urllib.request

url = "http://127.0.0.1:8000/health"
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
                    JENKINS_NODE_COOKIE=dontKillMe PYTHONUNBUFFERED=1 nohup "$VENV_PYTHON" -u "$TARGET_DIR/monitor.py" >> "$MONITOR_LOG" 2>&1 </dev/null &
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
                    JENKINS_NODE_COOKIE=dontKillMe PYTHONUNBUFFERED=1 nohup "$VENV_PYTHON" -u "$TARGET_SCRIPT" >> "$LOG_FILE" 2>&1 </dev/null &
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
