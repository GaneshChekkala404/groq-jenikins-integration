pipeline {
    agent any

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
    }

    post {
        always {
            echo "Build result: ${currentBuild.currentResult}"
            echo "Build number: ${env.BUILD_NUMBER}"
            echo "Build URL: ${env.BUILD_URL}"
        }
    }
}
