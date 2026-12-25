# Groq Jenkins Integration

An AI-assisted Jenkins monitoring and human-approved remediation project running on a self-hosted HomeDroid Jenkins instance.

## Repository workflow

- `main` is the stable branch.
- `develop` is the integration branch used for active development.
- Jenkins reads the pipeline definition from `Jenkinsfile` in the configured branch.
- Changes to `develop` are tested by manually starting the Jenkins job until an inbound webhook or SCM polling strategy is deliberately configured.

## Jenkins job configuration

Create a Pipeline job and configure:

| Setting | Value |
| --- | --- |
| Definition | Pipeline script from SCM |
| SCM | Git |
| Repository | `https://github.com/GaneshChekkala404/groq-jenikins-integration.git` |
| Credentials | None while the repository is public |
| Branch specifier | `*/develop` |
| Script path | `Jenkinsfile` |

The pipeline checks out the repository, reports repository metadata, verifies that Python 3 is available, compiles Python files when present, and runs standard-library `unittest` tests when a `tests/` directory exists.

## Triggering builds from Slack

Build triggering from Slack does not require the Groq AI integration. A Slack bot can call the Jenkins REST API using a dedicated Jenkins service account and API token. Keep the Jenkins URL private, store credentials in the bot environment or a secret store, and allow only a fixed job name and an explicit build command. Do not put tokens in this repository or Slack messages.

For the current LAN-only Jenkins endpoint, a Slack bot running on the same HomeDroid host or LAN can call Jenkins directly. If the bot runs outside that network, use a private overlay network such as Tailscale or a secured gateway rather than exposing the Jenkins UI publicly.

## Separate AI feature-branch Jenkins job

The feature branch `feature/ai-failure-analysis-remediation` is built by a separate Jenkins Pipeline job so the existing `groq-jenkins-integration` job remains on `develop`.

Create a second Jenkins Pipeline job with these settings:

| Setting | Value |
| --- | --- |
| Job name | `ai-failure-analysis-remediation` |
| Definition | Pipeline script from SCM |
| SCM | Git |
| Repository | `https://github.com/GaneshChekkala404/groq-jenikins-integration.git` |
| Credentials | None while the repository is public |
| Branch specifier | `*/feature/ai-failure-analysis-remediation` |
| Script path | `Jenkinsfile` |

The new job uses the same repository pipeline but checks out only the AI feature branch. Keep `DEPLOY_SLACK_BOT` unchecked for feature validation. The feature pipeline validates code and tests; it must not replace the live Slack bot during ordinary feature builds.

### Slack commands for the feature job

The combined `slack_bot.py` supports these additional fixed-target commands:

| Command | Behaviour |
| --- | --- |
| `/build-feature` | Queues `ai-failure-analysis-remediation`. |
| `/build-feature-status` | Reads the latest feature-job build status. |
| `/build-feature-log` | Returns a bounded tail of the feature-job console log. |

The feature job name can be overridden with `JENKINS_FEATURE_JOB_NAME` in the bot's protected environment, but Slack users cannot supply arbitrary job names. Register all three commands in the same Slack app under **Features → Slash Commands**. The running combined bot must be updated from this feature branch before these commands will be recognized.


## AI failure analysis and human-approved remediation

The feature branch adds three cooperating processes/modules:

- `monitor.py` polls the configured Jenkins jobs and inspects completed `FAILURE` or `UNSTABLE` builds.
- `ai_analyzer.py` redacts common credential patterns, bounds the console-log excerpt, calls the Groq OpenAI-compatible Chat Completions endpoint, and validates a structured diagnosis plus an ordered `fix_plan`.
- `incident_service.py` persists incidents in SQLite, posts Block Kit notifications to Slack, and exposes approval/rejection endpoints used by the existing Socket Mode bot.

### Incident workflow

1. The monitor reads the latest completed build for each `JENKINS_MONITOR_JOBS` entry.
2. A local SQLite state table prevents the same Jenkins job/build pair from being analyzed repeatedly.
3. The monitor downloads console output, computes a SHA-256 digest, and sends a redacted, bounded excerpt to Groq.
4. The model returns a diagnosis, evidence, recommendation, an ordered repair plan, a confidence score, and a retry-safety signal. The confidence score is the model's own estimate, not a statistically calibrated probability. The repair plan is persisted and displayed in Slack for human review. Model output is treated as untrusted data and escaped before Slack rendering.
5. `retry_policy.py` independently chooses `RETRY_BUILD` or `MANUAL_REVIEW`. The default is manual review.
6. The incident API stores the analysis and posts it to the configured Slack channel.
7. Only an allowlisted Slack user can approve or reject a proposed retry.
8. On approval, the incident API atomically claims the pending incident, rechecks the original build and Jenkins job, and queues one retry. Duplicate approval is rejected.
9. The monitor follows the Jenkins queue item, discovers the assigned retry build, and records `RETRY_RUNNING`, `RETRY_SUCCEEDED`, `RETRY_FAILED`, or `RETRY_UNVERIFIED` in the incident audit record. Because Jenkins queue-item URLs are temporary, a 404 triggers a fallback lookup of recent job builds by the persistent `queueId` field; an uncorrelated expired queue item is marked `RETRY_UNVERIFIED` rather than falsely reported as a build failure or retried. A queue acknowledgement alone is not considered remediation success. Builds already used as an approved retry are linked to their source incident and are not offered another automated retry.

### Retry safety policy

A retry is proposed only when every condition is true:

- The Jenkins result is `FAILURE` or `UNSTABLE`.
- The exact job name is present in `JENKINS_RETRY_ALLOWED_JOBS`.
- The job is not parameterized.
- Groq classifies the cause as `INFRASTRUCTURE`.
- Confidence is at least `0.85`.
- Groq sets `retry_safe=true` and provides at least one evidence item.
- A user in `SLACK_ALLOWED_USER_IDS` explicitly approves the Slack action.

The incident service independently checks the allowlist, failure category, confidence threshold, evidence, parameterization, original build result, and one-retry state before making the Jenkins API request. The monitor then verifies the queued retry's actual result. `ABORTED` builds are never retried. No model-generated shell command is executed.

The current Jenkins integration and feature-validation jobs are parameterized by the deployment/diagnostic booleans in the Jenkinsfile. They therefore receive `MANUAL_REVIEW`, not an automatic retry. This is intentional. Add a separate non-parameterized job to the retry allowlist only after validating its behavior.

### Runtime configuration

Keep secrets outside Git in the existing protected files:

- `secrets/jenkins.env`: `JENKINS_URL`, `JENKINS_USER`, `JENKINS_API_TOKEN` (or legacy `JENKINS_TOKEN`).
- `secrets/groq.env`: `GROQ_API_KEY`, optional `GROQ_MODEL`, `GROQ_API_URL`.
- `secrets/slack.env`: `SLACK_BOT_TOKEN`, `SLACK_CHANNEL_ID`, and the existing Slack bot credentials/allowlist.

Set `JENKINS_MONITOR_JOBS` to a comma-separated list of exact Jenkins job names. Set `JENKINS_RETRY_ALLOWED_JOBS` separately and deliberately; leave it empty to disable retries. The default model is `openai/gpt-oss-120b`. The local incident database defaults to `ai_incidents.db`; monitor deduplication state defaults to `monitor_state.db`.

### Deploying the AI services

The feature-branch Jenkinsfile has a separate opt-in boolean parameter, `DEPLOY_AI_SERVICES`. It defaults to false and does not restart the Slack bot.

After the feature pipeline has passed validation and tests:

1. Open the dedicated `ai-failure-analysis-remediation` Jenkins job.
2. Select **Build with Parameters**.
3. Set `DEPLOY_AI_SERVICES=true`; leave `DEPLOY_SLACK_BOT=false`.
4. The pipeline installs `settings.py`, `ai_analyzer.py`, `retry_policy.py`, `monitor.py`, and `incident_service.py` under `/mnt/homedroid/jenkins-ai`.
5. It starts the incident API on `127.0.0.1:8090`, verifies its service identity through `/health`, then starts the monitor.
6. Review `incident_service.log` and `monitor.log` through the Jenkins diagnostic stage or the host's normal log access. The monitor records retry build numbers/URLs and the final Jenkins result (`SUCCESS` or a failure result) in the incident record.

The API binds to loopback and must not be exposed publicly. The incident database and monitor state database are separate from the older prototype databases to avoid overwriting them.

### Security and limitations

Log redaction uses patterns for common token, password, authorization-header, and private-key formats. Pattern-based redaction is not a guarantee that every secret format is removed. Keep Jenkins credential masking enabled, avoid printing secrets in build logs, and do not send highly sensitive build logs to an external model without an approved data-handling decision.

The first remediation is intentionally limited to one retry of an allowlisted, non-parameterized job. It does not edit source code, change Jenkins configuration, or execute generated shell commands. A successful queue response means Jenkins accepted a retry request; it does not mean the retry build passed.

## Secrets

Never commit `.env` files, Jenkins API tokens, Slack tokens, Groq API keys, private keys, or generated credential files. Use Jenkins Credentials and protected environment files on the host.

## Development

Use feature branches or `develop` for changes. Validate changes in Jenkins before merging stable code into `main`.

## Slack commands for Jenkins

The repository includes `slack_jenkins_commands.py`, a Socket Mode command handler. It provides:

| Command | Behaviour |
| --- | --- |
| `/build` | Queues a build of the one configured Jenkins job. It does not accept a job name or arbitrary parameters from Slack. |
| `/build-status` | Reports the latest build number, state/result, and Jenkins URL. |
| `/build-log` | Fetches the latest build's console output and returns only the last configured number of characters. |

### Slack app setup

1. Use a Slack app with **Socket Mode** enabled.
2. Create an app-level token with `connections:write`.
3. Add the `commands` bot scope, install/reinstall the app, and add the three slash commands `/build`, `/build-status`, and `/build-log`. With Socket Mode enabled, Slack delivers slash command payloads over the socket connection; no public Jenkins endpoint is required.
4. Ensure the app has permission to respond to commands. Invite the bot to the channel where commands will be used.
5. Set the environment variables shown in `.env.example`. Set `SLACK_ALLOWED_USER_IDS` to the exact Slack member IDs allowed to invoke these operations.
6. Install dependencies with `python3 -m pip install -r requirements.txt`.
7. Start the handler with `python3 slack_jenkins_commands.py`.

Run it under a process supervisor (for example, a dedicated service) so it restarts after a crash or host reboot. Keep the environment file outside Git with restrictive permissions.

### Jenkins permissions and network

Use a dedicated Jenkins service account with only the permissions needed to read the configured job, read its build logs, and trigger builds. Generate an API token for that account. The bot must be able to reach `JENKINS_URL` over the private LAN or Tailscale network. Do not expose Jenkins publicly just to make Slack commands work.

The command handler uses a fixed configured job, requires an allowlisted Slack user, and never executes shell commands or accepts Jenkins URLs from Slack input. Jenkins API-token authentication is used; if your Jenkins security configuration still returns HTTP 403, verify job permissions and crumb configuration rather than disabling CSRF protection.

**Deployment note:** this command handler is a separate Socket Mode process. If you already run another Socket Mode process using the same Slack app, consolidate the command handlers into that existing process or use a dedicated Slack app for these commands. Do not blindly start a second listener and assume Slack will route every interaction to the intended process.

## Combined Slack bot

`slack_bot.py` combines the existing AI incident notification/approval handlers with the three Jenkins slash commands. Run this one Socket Mode process; do not run a second Socket Mode listener for the same Slack app.

### Jenkins environment

The combined bot loads these files from its `secrets/` directory, without overwriting variables already exported by the process:

- `secrets/slack.env`: `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `SLACK_SIGNING_SECRET`, and `SLACK_ALLOWED_USER_IDS`.
- `secrets/jenkins.env`: `JENKINS_URL`, `JENKINS_USER`, `JENKINS_API_TOKEN`.

Optional variables: `JENKINS_JOB_NAME` (defaults to `groq-jenikins-integration`), `SLACK_CHANNEL_ID`, `INCIDENT_API`, `JENKINS_CONSOLE_LOG_LIMIT`, and `JENKINS_HTTP_TIMEOUT`.

Set `SLACK_ALLOWED_USER_IDS` to the comma-separated Slack member IDs permitted to trigger builds or read build logs. This is required; the bot refuses to start without it. Use a dedicated Jenkins service account with only job read/build permissions. Keep both environment files outside Git and restrict their permissions (directory 700, files 600).

### Register slash commands in Slack

In the Slack app configuration, enable Socket Mode, ensure the bot has the `commands` scope, then create these three slash commands:

- `/build`
- `/build-status`
- `/build-log`

The existing Socket Mode connection delivers command payloads, so a public request URL is not needed. Reinstall the Slack app after changing scopes. The bot must be invited to the channel used for incident notifications.

### Run on HomeDroid

From the project directory, activate the existing virtual environment and run:

```sh
. venv/bin/activate
python3 slack_bot.py
```

Run this as the single existing Slack bot process under your process supervisor. Stop the previous `slack_bot.py` process before replacing its file and restarting it. Do not print or paste the contents of either secrets file when troubleshooting.

The `/build` command queues the configured job; `/build-status` reads the latest build; `/build-log` returns a bounded tail of the latest console output. These commands do not invoke Groq.

### Deploy from Jenkins

The Jenkinsfile has an opt-in boolean parameter named `DEPLOY_SLACK_BOT`, defaulting to `false`. Ordinary validation builds do not touch the running bot.

To deploy, open the Jenkins job's **Build with Parameters** page, enable `DEPLOY_SLACK_BOT`, and start the build. The deploy stage expects the Jenkins agent to run on the HomeDroid host (or have the same filesystem and process namespace) and requires access to:

- `/mnt/homedroid/jenkins-ai/`
- `/mnt/homedroid/jenkins-ai/venv/bin/python`
- `/mnt/homedroid/jenkins-ai/secrets/slack.env`
- `/mnt/homedroid/jenkins-ai/secrets/jenkins.env`

The stage backs up the current `slack_bot.py`, installs the checked-out version, attempts to stop an existing process running that exact script, and starts the updated bot with the existing virtualenv. It writes `slack_bot.pid` and appends output to `slack_bot.log`. If the new process exits immediately, the previous script file is restored. Review Jenkins console output and then test the Slack commands.

**Important:** a successful pipeline validation does not prove deployment access. If the Jenkins agent is isolated in a container/PRoot namespace, or runs under an account without write/process permissions for the target, the deploy stage will fail its preflight checks. Do not expose secrets in build logs. The deploy stage intentionally does not print environment values.
