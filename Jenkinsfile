pipeline {
    agent any

    options {
        timestamps()
        timeout(time: 15, unit: 'MINUTES')
        disableConcurrentBuilds()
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
    }

    post {
        always {
            echo "Build result: ${currentBuild.currentResult}"
        }
    }
}
