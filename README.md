# AI-Powered Jenkins Incident Detection and Human-Approved Remediation

An end-to-end DevOps/SRE portfolio project that monitors Jenkins builds, uses Groq to analyze failed build logs, records incidents, notifies Slack, and supports a **human-approved, policy-limited Jenkins retry**.

> **Safety first:** the model analyzes and recommends. It never executes model-generated shell commands. A retry is a fixed action, restricted by a job allowlist and explicit Slack approval. This repository is a learning/portfolio implementation, not a production-hardened incident-management platform.

## What it does

1. Polls selected Jenkins jobs and detects completed failed/unstable builds.
2. Retrieves console output, redacts common secret patterns, and limits the log excerpt.
3. Sends the sanitized excerpt to the Groq Chat Completions API for structured diagnosis.
4. Applies deterministic retry rules independently of the model.
5. Persists incidents and audit state in SQLite through a local FastAPI service.
6. Sends an incident summary and repair plan to Slack.
7. Allows an authorized Slack user to approve or reject an eligible retry.
8. Queues at most one retry, tracks the Jenkins queue/build, and records the actual result.

## Architecture

```text
Jenkins jobs
    |
    v
monitor.py ---- fetch build metadata + console log
    |
    v
ai_analyzer.py ---- redact + bound logs + Groq diagnosis
    |
    v
retry_policy.py ---- deterministic RETRY_BUILD / MANUAL_REVIEW
    |
    v
incident_service.py ---- FastAPI + SQLite + Slack notification
    |
    v
slack_bot.py ---- human approval / rejection
    |
    v
Jenkins API ---- one allowlisted retry
    |
    v
monitor.py ---- verify queued retry's final result
```

## Repository layout

| Path | Purpose |
| --- | --- |
| `Jenkinsfile` | Jenkins validation, tests, preflight, and opt-in HomeDroid deployment stages. |
| `monitor.py` | Polls Jenkins, analyzes completed failures, creates incidents, and verifies approved retries. |
| `ai_analyzer.py` | Redacts common secrets and requests/validates structured Groq analysis. |
| `retry_policy.py` | Deterministic retry eligibility policy. |
| `incident_service.py` | FastAPI endpoints, SQLite persistence, Slack incident notifications, approval checks, and retry execution. |
| `slack_bot.py` | Combined Slack Socket Mode bot for incident approval/rejection and Jenkins slash commands. |
| `slack_jenkins_commands.py` | Standalone legacy Jenkins slash-command bot. Do not run it alongside the combined bot using the same Slack app. |
| `settings.py` | Loads protected environment files and validates shared configuration. |
| `requirements.txt` | Python runtime dependencies. |
| `.env.example` | Placeholder configuration reference. It contains no real credentials. |
| `tests/` | Unit tests for analysis, monitor behavior, incident service, and retry policy. |
| `docs/OPERATIONS.md` | Complete setup, configuration, Jenkins, Slack, deployment, testing, troubleshooting, and cleanup guide. |

## Start here

Read **[the complete operations guide](docs/OPERATIONS.md)** before deploying. It documents each file and the full process from an empty host to a tested workflow.

### Quick local validation

Requires Python 3 and network access only if you run a real Groq/Jenkins integration. Unit tests mock external calls.

```bash
git clone https://github.com/GaneshChekkala404/groq-jenikins-integration.git
cd groq-jenikins-integration
git checkout feature/ai-failure-analysis-remediation

python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

python -m py_compile settings.py ai_analyzer.py retry_policy.py monitor.py incident_service.py slack_bot.py
python -m unittest discover -s tests -p 'test_*.py' -v
```

The deployment Jenkinsfile currently targets the existing HomeDroid runtime at `/mnt/homedroid/jenkins-ai`; it is not a generic cloud deployment pipeline. Follow the operations guide and inspect the deployment assumptions before enabling deployment parameters.

## Start all runtime services

On the HomeDroid host, after the application files, virtual environment, dependencies, and protected `secrets/` files are in place, start the three application processes with:

```bash
chmod +x start_all.sh
./start_all.sh
```

The script starts the FastAPI incident API on `127.0.0.1:8090`, then the Jenkins monitor, then the combined Slack Socket Mode bot. It validates required configuration and Python imports before starting anything, checks the API health endpoint, records PID files, and writes service logs beside the application files. Re-running it detects existing project processes and leaves them running rather than starting duplicates.

Expected runtime files (never commit these):

- `incident_service.pid`, `monitor.pid`, `slack_bot.pid`
- `incident_service.log`, `monitor.log`, `slack_bot.log`
- `secrets/jenkins.env`, `secrets/groq.env`, `secrets/slack.env`

The script assumes the project root contains `venv/bin/python` and the three protected secret files. Set `PROJECT_DIR` or `PYTHON` only when your deployment uses a different location. It does not install packages, start Jenkins, restart other HomeDroid services, or prove that Slack has completed its Socket Mode connection; inspect `slack_bot.log` for that confirmation.

## Safety model and current scope

- Retry is disabled unless an exact Jenkins job is listed in `JENKINS_RETRY_ALLOWED_JOBS`.
- Only `FAILURE` or `UNSTABLE` results can be considered; `ABORTED` is not retryable.
- The job must be non-parameterized and the diagnosis must meet the configured infrastructure category, confidence, retry-safety, and evidence checks.
- An authorized Slack user must explicitly approve.
- The incident service revalidates eligibility at execution time.
- One retry maximum; retry builds are linked to their source incident to prevent retry chains.
- Queue acceptance is not success. The monitor verifies the final Jenkins result; uncertain outcomes are recorded as `RETRY_UNVERIFIED`.
- Log redaction is pattern-based and cannot guarantee removal of every possible secret.
- The model's confidence is self-reported, not a calibrated probability.

## Validation evidence

The feature branch was previously validated in Jenkins build **#17** with **43/43 unit tests passing**. A controlled infrastructure-failure scenario also completed one human-approved retry and was recorded as `RETRY_SUCCEEDED`. These are recorded test results, not a guarantee that every environment or failure mode is covered.

Some later notification diagnostics were not conclusively verified. Re-run the documented checks in your own environment before presenting Slack delivery as fully validated.

## Security and production status

Do not commit real `.env` files, API tokens, database files, logs, private keys, or Jenkins credentials. Use a dedicated least-privilege Jenkins service account, restrict Slack command/approval users, keep the incident API bound to loopback unless you add proper authentication and TLS, and protect the host and SQLite files.

**Not production-ready:** API authentication, TLS, comprehensive secret detection, robust service supervision, operational metrics/alerting, backup/restore procedures, and broader integration testing still need work.

## License

No license is currently declared. Add a license file before inviting reuse or contributions under explicit terms.
