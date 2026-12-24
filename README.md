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
