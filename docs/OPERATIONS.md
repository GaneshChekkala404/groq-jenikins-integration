# Operations Guide: From Setup to End-to-End Validation

This guide describes the current implementation in this repository. It is written for a self-hosted Jenkins host and the existing HomeDroid deployment layout. Commands are examples; adapt paths and service management to your own Linux host.

## 1. Scope and deployment topology

The project has three runtime processes:

1. **Incident API**: FastAPI/Uvicorn on `127.0.0.1:8090`.
2. **Jenkins monitor**: polls Jenkins, calls Groq, creates incidents, and verifies approved retries.
3. **Combined Slack bot**: Slack Socket Mode listener for incident approval/rejection and Jenkins slash commands.

SQLite stores incident history and monitor deduplication state. Jenkins is accessed through its HTTP API. Groq is accessed through its OpenAI-compatible Chat Completions endpoint.

The checked-in `Jenkinsfile` is tailored to the existing HomeDroid deployment path `/mnt/homedroid/jenkins-ai` and its virtual environment. The pipeline agent must be able to access that filesystem and process namespace. A generic remote Jenkins agent or isolated container will not automatically satisfy these assumptions.

## 2. Requirements

- Jenkins with a Pipeline job configured to use this repository through SCM.
- Python 3 on the deployment host. The existing HomeDroid deployment uses `/mnt/homedroid/jenkins-ai/venv/bin/python`.
- A Jenkins service account and API token with only the permissions needed to inspect configured jobs, read build logs, and trigger an approved build.
- A Groq API key and an account/model that can access the configured model.
- A Slack app with Socket Mode enabled, bot token, app-level token, and the required scopes.
- Network connectivity from the monitor to Jenkins and Groq, from the bot to Slack, and from the incident service to Jenkins and Slack.
- Persistent writable storage for SQLite databases and logs.

## 3. Clone and validate the code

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

The test suite uses Python's standard-library `unittest`; no separate pytest dependency is required by the current tests. Tests should not require live Jenkins, Slack, or Groq credentials.

## 4. Understand every source file

### `settings.py`
Shared configuration loader. It reads, in order, `secrets/jenkins.env`, `secrets/groq.env`, and `secrets/slack.env`. Existing process environment variables take precedence because values are loaded with `os.environ.setdefault`. It also provides required-variable, comma-separated-list, and Jenkins-credential helpers.

### `ai_analyzer.py`
Prepares console logs for external analysis. It redacts common credential patterns, bounds the submitted log excerpt, calls the Groq OpenAI-compatible endpoint, parses the model response, and validates the structured fields such as failure category, evidence, fix plan, confidence, and retry-safety flag. Redaction is best-effort, not a guarantee.

### `retry_policy.py`
Contains the deterministic decision function `choose_remediation`. It does not execute a retry. It checks build result, exact job allowlist, parameterization, failure category, confidence, retry-safety signal, and evidence. The default action is manual review.

### `monitor.py`
Polls the configured Jenkins jobs. It records processed job/build pairs in a local SQLite state database, retrieves build metadata and console output, invokes the analyzer and policy, then posts incidents to the API. It also follows approved retry queue items and updates the incident with the actual retry result. Queue-item expiration has a `queueId` lookup fallback; unresolved outcomes are marked unverified rather than guessed.

### `incident_service.py`
Runs the FastAPI incident service. It stores analysis and state in SQLite, sends Slack Block Kit notifications, authorizes approval/rejection requests, rechecks retry eligibility, and queues only the fixed retry action. It records retry lineage and final retry state. The API currently has no production-grade authentication layer; keep it on loopback/private host access.

### `slack_bot.py`
The combined Slack Socket Mode bot. It handles incident approval/rejection actions and the Jenkins slash commands `/build`, `/build-status`, and `/build-log`. It loads its environment files from the project's `secrets/` directory. Run only one Socket Mode listener for the same Slack app.

### `slack_jenkins_commands.py`
An older standalone Socket Mode implementation for the three Jenkins slash commands. It is retained for reference/standalone use. Do not start it at the same time as `slack_bot.py` with the same Slack app, because both listeners would compete for events.

### `Jenkinsfile`
Checks out the configured branch, validates the HomeDroid Python runtime and dependencies, compiles Python files, runs unit tests, and exposes opt-in stages for diagnostics, preflight, AI services deployment, and Slack bot deployment. All operational booleans default to false.

### `tests/`
- `test_ai_analyzer.py`: redaction, bounded log handling, response parsing/validation, and mocked Groq request behavior.
- `test_retry_policy.py`: deterministic retry eligibility and manual-review cases.
- `test_incident_service.py`: incident persistence, API behavior, approval/retry validation, and state handling.
- `test_monitor.py`: monitor behavior and incident/retry processing.
- `test_monitor_history.py`: build-history pagination and incremental scan behavior.

## 5. Configure secrets outside Git

For the HomeDroid layout, create the directory and files on the host, not in the repository:

```bash
mkdir -p /mnt/homedroid/jenkins-ai/secrets
chmod 700 /mnt/homedroid/jenkins-ai/secrets
touch /mnt/homedroid/jenkins-ai/secrets/jenkins.env
touch /mnt/homedroid/jenkins-ai/secrets/groq.env
touch /mnt/homedroid/jenkins-ai/secrets/slack.env
chmod 600 /mnt/homedroid/jenkins-ai/secrets/*.env
```

Populate each file locally. Never paste the real values into GitHub, source code, screenshots, or chat.

### `secrets/jenkins.env`

```dotenv
JENKINS_URL=http://127.0.0.1:8080
JENKINS_USER=your-jenkins-service-account
JENKINS_API_TOKEN=replace-with-real-api-token
JENKINS_JOB_NAME=groq-jenkins-integration
JENKINS_FEATURE_JOB_NAME=ai-failure-analysis-remediation
JENKINS_MONITOR_JOBS=groq-jenkins-integration,ai-failure-analysis-remediation
# Keep empty initially. Add only a dedicated, non-parameterized test job after validation.
JENKINS_RETRY_ALLOWED_JOBS=
```

Use the Jenkins base URL reachable from the host. Do not use a temporary LAN IP in committed files. If Jenkins is served under a context path, include it in `JENKINS_URL`.

### `secrets/groq.env`

```dotenv
GROQ_API_KEY=replace-with-real-groq-key
GROQ_API_URL=https://api.groq.com/openai/v1/chat/completions
GROQ_MODEL=openai/gpt-oss-120b
GROQ_TIMEOUT_SECONDS=60
AI_MAX_LOG_CHARACTERS=18000
```

### `secrets/slack.env`

```dotenv
SLACK_BOT_TOKEN=xoxb-replace-with-real-bot-token
SLACK_APP_TOKEN=xapp-replace-with-real-app-token
SLACK_SIGNING_SECRET=replace-with-real-signing-secret
SLACK_CHANNEL_ID=replace-with-channel-id
SLACK_ALLOWED_USER_IDS=U00000000000
```

Use actual Slack member IDs in the allowlist, separated by commas. Only users listed there should be able to approve incidents or invoke restricted commands.

Other useful settings:

| Variable | Purpose | Default/current behavior |
| --- | --- | --- |
| `JENKINS_MONITOR_JOBS` | Comma-separated exact job names polled by monitor | Two project jobs if unset |
| `JENKINS_RETRY_ALLOWED_JOBS` | Exact jobs eligible for retry consideration | Empty, so retries disabled |
| `INCIDENT_API` | Monitor/bot URL for incident API | `http://127.0.0.1:8090` |
| `INCIDENT_DB_PATH` | Incident SQLite path | `ai_incidents.db` in project directory unless overridden |
| `MONITOR_STATE_DB` | Monitor deduplication SQLite path | `monitor_state.db` in project directory unless overridden |
| `JENKINS_POLL_INTERVAL` | Poll interval in seconds | `60`, with a 15-second minimum |
| `JENKINS_HTTP_TIMEOUT` | Jenkins HTTP timeout | `20` seconds for monitor/API |
| `JENKINS_CONSOLE_LOG_LIMIT` | Maximum Slack console-log response size | Bot-specific default |
| `LOG_LEVEL` | Python log level | `INFO` |

The exact environment variables read by each component are defined in the source code. Keep `.env.example` as a placeholder reference only.

## 6. Prepare the Python runtime on HomeDroid

If using the existing runtime, the expected interpreter is:

```text
/mnt/homedroid/jenkins-ai/venv/bin/python
```

Install dependencies into that virtual environment:

```bash
cd /mnt/homedroid/jenkins-ai
python3 -m venv venv
./venv/bin/python -m pip install --upgrade pip
./venv/bin/python -m pip install -r requirements.txt
```

Copy/checkout the project files into `/mnt/homedroid/jenkins-ai` using your normal deployment method. Do not overwrite the `secrets/` directory or SQLite database files when updating code.

## 7. Configure Jenkins jobs

Create a Pipeline job for validation/deployment.

| Setting | Value |
| --- | --- |
| Definition | Pipeline script from SCM |
| SCM | Git |
| Repository URL | `https://github.com/GaneshChekkala404/groq-jenikins-integration.git` |
| Branch specifier | `*/feature/ai-failure-analysis-remediation` |
| Script path | `Jenkinsfile` |

The existing project uses a dedicated job named `ai-failure-analysis-remediation` for this feature branch. Keep the older `groq-jenkins-integration` job on its intended branch; do not silently repoint a live job.

The Jenkins agent must be the HomeDroid host/runtime (or share the same filesystem and process namespace) for deployment stages. The Jenkinsfile checks for `/mnt/homedroid/jenkins-ai/venv/bin/python`.

### Jenkins parameters

| Parameter | Default | Use |
| --- | --- | --- |
| `PREFLIGHT_AI_SERVICES` | `false` | Read-only checks of runtime, secret-file presence, Jenkins jobs, bot compatibility, and API port. |
| `DEPLOY_AI_SERVICES` | `false` | Installs/starts the monitor and incident API. |
| `DEPLOY_SLACK_BOT` | `false` | Backs up and replaces/restarts the combined Slack bot. |
| `DIAGNOSE_SLACK_BOT` | `false` | Reads bot process state and recent logs without printing secret values. |

Run an ordinary build first. It performs checkout, runtime validation, Python syntax validation, and unit tests. Do not enable deployment until these checks pass and the deployment target is correct.

## 8. Configure the Slack app

Use one Slack app for the combined bot.

1. Enable Socket Mode.
2. Create an app-level token with `connections:write`.
3. Add the bot token scope `commands`; add the scopes required for posting messages and handling the interactions used by the app.
4. Install/reinstall the app after changing scopes.
5. Register these slash commands:
   - `/build`
   - `/build-status`
   - `/build-log`
6. Invite the bot to the channel configured by `SLACK_CHANNEL_ID`.
7. Set `SLACK_ALLOWED_USER_IDS` to the Slack member IDs allowed to invoke these commands and approve/reject incidents.
8. Start the combined `slack_bot.py` process.

Socket Mode delivers command and interaction payloads over the app-level socket connection; a public request URL is not required. Do not expose Jenkins or the incident API to the public internet to make Slack work.

### Commands

| Command | Behavior |
| --- | --- |
| `/build` | Queues the one configured Jenkins job. |
| `/build-status` | Reads the latest build status. |
| `/build-log` | Returns a bounded tail of the latest build console log. |

The combined bot is the recommended process. `slack_jenkins_commands.py` is a separate/older alternative; do not run both against the same Slack app.

## 9. Deploy and start the services

### Preflight first

In Jenkins, open the feature job and select **Build with Parameters**. Enable only `PREFLIGHT_AI_SERVICES`. Review the console output. The preflight verifies expected paths and secret-file presence without printing secret values.

### Deploy AI services

After preflight passes:

1. Select **Build with Parameters** for `ai-failure-analysis-remediation`.
2. Set `DEPLOY_AI_SERVICES=true`.
3. Keep `DEPLOY_SLACK_BOT=false` unless you intentionally want a separate bot deployment.
4. Start the build and inspect every stage.
5. Confirm the incident API health endpoint locally:

```bash
curl --fail --silent http://127.0.0.1:8090/health
```

Expected service identity includes `"status":"ok"` and service name `jenkins-ai-incident-service`. This confirms the API health endpoint, not full end-to-end Slack delivery.

6. Check the monitor and incident-service logs using your host's normal log access. Do not paste secrets or full unredacted environment output into tickets or chat.

The API is expected to bind to loopback on port 8090. Do not expose it publicly without adding authentication, authorization, TLS, and network controls.

### Deploy the combined Slack bot

Only after verifying Slack configuration and the current bot behavior:

1. Run the feature job with `DEPLOY_SLACK_BOT=true`.
2. Keep `DEPLOY_AI_SERVICES=false` unless both deployments are intentionally needed.
3. Confirm the pipeline reports the deployment stage completed.
4. Confirm there is one intended `slack_bot.py` process and a connected Socket Mode session.
5. Test a harmless slash command such as `/build-status` before testing build triggering or incident approval.

The deploy stage expects the Jenkins agent to access the HomeDroid project directory, virtualenv, secrets files, and process namespace. A successful syntax/test build alone does not prove that deployment is possible.

## 10. Validate the end-to-end workflow safely

Start with a dedicated disposable Jenkins test job. Do not add a production job to the retry allowlist.

1. Configure the monitor to watch the test job by adding its exact name to `JENKINS_MONITOR_JOBS`.
2. Keep `JENKINS_RETRY_ALLOWED_JOBS` empty for the first failure-analysis tests. Confirm the incident is classified and routed to manual review.
3. Test different failure types: application/test failure, missing configuration, and a controlled transient infrastructure failure. Use harmless simulated errors, not real service outages.
4. Verify the incident record includes the job/build identity, category, root cause, evidence, fix plan, recommendation, and proposed action.
5. Verify the Slack message is delivered and that only allowlisted users can approve/reject.
6. Verify an unauthorized user cannot approve.
7. Verify duplicate approval is rejected.
8. Only after all checks, add the disposable, non-parameterized test job to `JENKINS_RETRY_ALLOWED_JOBS`.
9. Restart/reload the relevant services so they read the updated environment.
10. Cause one controlled transient infrastructure failure and approve the proposed retry in Slack.
11. Confirm that the monitor records the assigned retry build number and final Jenkins result. A successful queue response is not enough.
12. Confirm a failed retry does not create another automatic retry chain.

Expected retry states include `RETRY_QUEUED`, `RETRY_RUNNING`, `RETRY_SUCCEEDED`, `RETRY_FAILED`, and `RETRY_UNVERIFIED`. The monitor should not report success until it reads the actual retry build result.

## 11. Troubleshooting

### Jenkins API returns 401/403
- Confirm the service account is enabled and the API token is current.
- Confirm it has the required job read/build permissions.
- Confirm the configured URL includes any Jenkins context path.
- Check Jenkins CSRF/crumb behavior and the API client's handling. Do not disable CSRF protection as a shortcut.

### Monitor exits during startup
- Confirm `JENKINS_URL`, `JENKINS_USER`, and `JENKINS_API_TOKEN` are loaded.
- Confirm the three environment files are under the same project's `secrets/` directory from which the Python module is run.
- Confirm Jenkins is reachable from the monitor host.
- Inspect the first traceback lines, but redact credentials before sharing logs.

### Incident API health check fails
- Confirm Uvicorn is running and listening on `127.0.0.1:8090`.
- Check whether another process already owns port 8090.
- Inspect `incident_service.log` for startup errors.
- Confirm the runtime has FastAPI, Uvicorn, HTTPX, and Pydantic dependencies installed.

### Incident created but Slack message is missing
- Incident persistence and Slack notification are separate operations. A stored incident does not prove Slack delivery.
- Confirm `SLACK_BOT_TOKEN` and `SLACK_CHANNEL_ID` are available to the incident-service process.
- Confirm the bot token has permission to post in the target channel and the bot is a member of that channel.
- Inspect incident-service logs for missing-token warnings or Slack API exceptions.
- Verify the service was restarted after changing its environment files.
- Do not print the token to test whether it exists. Log only whether a variable is set.

### Slack approval does not trigger a retry
- Confirm the combined bot is connected in Socket Mode.
- Confirm there is only one intended listener for that Slack app.
- Confirm the acting Slack member ID is in `SLACK_ALLOWED_USER_IDS`.
- Confirm the incident's proposed action is `RETRY_BUILD`, not `MANUAL_REVIEW`.
- Confirm the job is allowlisted, non-parameterized, and the original build remains eligible.
- Check the bot and incident API logs for the decision action and API response.

### Retry remains unverified
- Check whether the Jenkins queue item still exists.
- Check whether the retry build was assigned a build number and whether its `queueId` matches the recorded queue item.
- If the queue item expired and no matching build can be established, `RETRY_UNVERIFIED` is the safe result. Do not manually relabel it successful without evidence.

## 12. Stop and clean up

Stop the three project processes using the process supervisor or the PID files created by your deployment. Verify the exact process command line before sending a signal; do not kill unrelated Python or Jenkins processes.

Back up the SQLite databases before deleting anything:

- `ai_incidents.db`
- `monitor_state.db`

Keep the protected `secrets/` directory and database backups outside Git. If you are decommissioning the project, revoke the Jenkins API token, Slack bot/app tokens, and Groq API key in their respective consoles. Remove only the project-specific service processes and files; do not remove shared HomeDroid services or shared Python environments.

## 13. Security limitations and production hardening

This project is intentionally constrained, but it is not production-ready. Before production use, add at least:

- Authentication and authorization for every incident API endpoint.
- TLS and strict network access controls.
- A dedicated least-privilege Jenkins service identity and scoped Slack permissions.
- Stronger secret detection and a documented data policy for sending logs to an external LLM.
- Durable service supervision, health monitoring, structured logs, rotation, and alerting.
- Database backup/restore and retention procedures.
- Concurrency/race testing, rate limits, and failure-injection tests.
- Calibrated decision thresholds and human review of model quality.
- A formal threat model and security review.

## 14. Known implementation facts

- The current deployment Jenkinsfile expects an existing HomeDroid virtual environment at `/mnt/homedroid/jenkins-ai/venv`.
- The AI incident API listens on loopback port 8090 in the documented deployment.
- The retry allowlist is empty by default. Keep it empty until a dedicated non-parameterized test job has been validated.
- The model's confidence is self-reported and must not be treated as a calibrated probability.
- Pattern-based redaction can miss unknown secret formats.
- The combined bot is `slack_bot.py`; the standalone `slack_jenkins_commands.py` should not be run simultaneously with it using the same Slack app.
- Previous Jenkins validation recorded 43/43 tests passing in build #17 and one controlled, human-approved retry reaching `RETRY_SUCCEEDED`. Later Slack notification behavior still requires fresh verification in the target environment.
