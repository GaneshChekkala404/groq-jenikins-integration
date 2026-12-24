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
