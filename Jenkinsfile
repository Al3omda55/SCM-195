pipeline {
    agent any

    environment {
        ASSIGNMENT_NUM = "195"
        K8S_NAMESPACE  = "scm-195"
        IMAGE_TAG      = "${env.BUILD_NUMBER ?: '1.0'}"
        JWT_SECRET     = credentials('scm-195-jwt-secret')
    }

    stages {
        stage('Checkout & Git Commit Info') {
            steps {
                powershell 'git rev-parse --short HEAD'
            }
        }
        stage('Unit & Integration Tests') {
            steps {
                powershell '''
                    $ErrorActionPreference = "Stop"
                    python -m grpc_tools.protoc -I./proto --python_out=./service-a --grpc_python_out=./service-a ./proto/capacity.proto
                    python -m grpc_tools.protoc -I./proto --python_out=./service-b --grpc_python_out=./service-b ./proto/capacity.proto
                '''
            }
        }
        stage('Build Docker Images') {
            steps {
                powershell '''
                    $ErrorActionPreference = "Stop"
                    docker build -f service-b/Dockerfile -t service-b-195:${env:IMAGE_TAG} .
                    docker build -f service-a/Dockerfile -t service-a-195:${env:IMAGE_TAG} .
                '''
            }
        }
        stage('Load Images & Deploy to Kubernetes') {
            steps {
                powershell '''
                    $ErrorActionPreference = "Stop"
                    kind load docker-image service-b-195:${env:IMAGE_TAG}
                    kind load docker-image service-a-195:${env:IMAGE_TAG}
                    kubectl apply -f k8s/namespace.yaml
                    kubectl create secret generic scm-195-secret -n scm-195 --from-literal=JWT_SECRET="$env:JWT_SECRET" --dry-run=client -o yaml | kubectl apply -f -
                    kubectl apply -f k8s/service-b.yaml
                    kubectl apply -f k8s/service-a.yaml
                    kubectl set image deployment/service-b-195 service-b-195=service-b-195:${env:IMAGE_TAG} -n scm-195
                    kubectl set image deployment/service-a-195 service-a-195=service-a-195:${env:IMAGE_TAG} -n scm-195
                    kubectl rollout status deployment/service-b-195 -n scm-195
                    kubectl rollout status deployment/service-a-195 -n scm-195
                '''
            }
        }
    }
}