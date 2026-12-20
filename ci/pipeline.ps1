$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path "test-results" | Out-Null
$LogFile = "test-results/ci_pipeline_execution.log"

Start-Transcript -Path $LogFile -Force
try {
    $CommitHash = git rev-parse --short HEAD
    $ImageTag = "1.0-$CommitHash"
    Write-Host "=== [CI/CD] Starting Pipeline for Assignment 195 | Commit: $CommitHash | Tag: $ImageTag ==="

    if (-not $env:JWT_SECRET -or $env:JWT_SECRET.Length -lt 16) {
        throw "JWT_SECRET environment variable must be set (min 16 chars) before running pipeline."
    }

    Write-Host "`n--- Step 1: Compiling Protobuf Contracts ---"
    .\.venv\Scripts\python.exe -m grpc_tools.protoc -I./proto --python_out=./service-a --grpc_python_out=./service-a ./proto/capacity.proto
    .\.venv\Scripts\python.exe -m grpc_tools.protoc -I./proto --python_out=./service-b --grpc_python_out=./service-b ./proto/capacity.proto

    Write-Host "`n--- Step 2: Running Automated API, Security & Integration Tests ---"
    .\.venv\Scripts\python.exe tests/test_all.py
    if ($LASTEXITCODE -ne 0) { throw "Automated test suite failed! Aborting pipeline." }

    Write-Host "`n--- Step 3: Building Version-Tagged Docker Images ---"
    docker build -f service-b/Dockerfile -t "service-b-195:$ImageTag" -t "service-b-195:1.0" .
    if ($LASTEXITCODE -ne 0) { throw "Docker build failed for service-b-195!" }

    docker build -f service-a/Dockerfile -t "service-a-195:$ImageTag" -t "service-a-195:1.0" .
    if ($LASTEXITCODE -ne 0) { throw "Docker build failed for service-a-195!" }

    Write-Host "`n--- Step 4: Loading Images into Local Kubernetes (kind) & Deploying ---"
    kind load docker-image "service-b-195:$ImageTag"
    kind load docker-image "service-a-195:$ImageTag"

    kubectl apply -f k8s/namespace.yaml
    kubectl create secret generic scm-195-secret -n scm-195 --from-literal=JWT_SECRET="$env:JWT_SECRET" --dry-run=client -o yaml | kubectl apply -f -
    kubectl apply -f k8s/service-b.yaml
    kubectl apply -f k8s/service-a.yaml

    kubectl set image deployment/service-b-195 "service-b-195=service-b-195:$ImageTag" -n scm-195
    kubectl set image deployment/service-a-195 "service-a-195=service-a-195:$ImageTag" -n scm-195

    kubectl rollout status deployment/service-b-195 -n scm-195 --timeout=90s
    kubectl rollout status deployment/service-a-195 -n scm-195 --timeout=90s

    kubectl get all -n scm-195
    Write-Host "`n=== [CI/CD] PIPELINE COMPLETED SUCCESSFULLY FOR COMMIT $CommitHash ==="
}
finally {
    Stop-Transcript
}