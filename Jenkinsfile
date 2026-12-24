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
                    find . -type f ! -path './.git/*' ! -path './.venv/*' ! -path './venv/*' | sort | head -200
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

        stage('Python syntax validation') {
            steps {
                sh '''
                    set -eu
                    if find . -type f -name "*.py" ! -path "./.venv/*" ! -path "./venv/*" | grep -q .; then
                        python3 -m compileall -q .
                        echo "Python syntax validation passed."
                    else
                        echo "No Python files found yet; syntax validation skipped."
                    fi
                '''
            }
        }

        stage('Unit tests') {
            steps {
                sh '''
                    set -eu
                    if [ -d tests ]; then
                        python3 -m unittest discover -s tests -p 'test_*.py' -v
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
                            tr '\\000' ' ' < "/proc/$BOT_PID/cmdline" || true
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
        args = [part.decode(errors="replace") for part in raw.split(b"\\0") if part]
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
