# SCM-195 — Cloud Allocation & Compute Credits Microservices

## 1. Assignment Parameters
- **Student ID:** `194`
- **Assignment Number (N):** `195`
- **Project:** Cloud: Allocation / Compute credits
  - **Service A (`service-a-195`):** Allocation transaction service exposing REST (`8000`), WebSocket (`8000/ws`), and internal SOAP 1.1 (`8081/soap`).
  - **Service B (`service-b-195`):** Compute credits capacity service exposing internal gRPC (`50051`).
- **Business Rule:** Standard instances cost `1` credit, Premium instances cost `2` credits; each allocation must request `1` to `2` instances maximum.
- **Initial Capacities:**
  - `195-R1`: `215` credits
  - `195-R2`: `220` credits
  - `195-R3`: `225` credits
- **Kubernetes Namespace:** `scm-195`

## 2. Dependency Versions
- **Python:** 3.15 (local) / `python:3.12-slim` (Docker containers)
- **Frameworks & Libraries:** FastAPI, Uvicorn, grpcio, grpcio-tools, protobuf, PyJWT, websockets, httpx
- **Container & Orchestration:** Docker Desktop, kind, kubectl, Jenkins / PowerShell CI

## 3. Local Setup & Running Services
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r service-a/requirements.txt
.\.venv\Scripts\python.exe -m grpc_tools.protoc -I./proto --python_out=./service-a --grpc_python_out=./service-a ./proto/capacity.proto
.\.venv\Scripts\python.exe -m grpc_tools.protoc -I./proto --python_out=./service-b --grpc_python_out=./service-b ./proto/capacity.proto

# Terminal 1 (Service B - gRPC)
.\.venv\Scripts\python.exe service-b/server.py

# Terminal 2 (Service A - REST, WS, SOAP)
$env:JWT_SECRET="scm-195-runtime-secret-key-2026-secure"
$env:GRPC_SERVER_ADDR="localhost:50051"
.\.venv\Scripts\python.exe service-a/app.py
```

## 4. Token Generation & Testing Commands
```powershell
$env:JWT_SECRET="scm-195-runtime-secret-key-2026-secure"
.\.venv\Scripts\python.exe scripts/generate_tokens.py
.\.venv\Scripts\python.exe tests/test_all.py
.\.venv\Scripts\python.exe clients/soap_clients.py
.\.venv\Scripts\python.exe clients/ws_clients.py 195-R1
```

## 5. Docker, Kubernetes & CI/CD Deployment
```powershell
# Build version-tagged images
docker build -f service-b/Dockerfile -t service-b-195:1.0 .
docker build -f service-a/Dockerfile -t service-a-195:1.0 .

# Run full automated CI/CD pipeline (Test -> Build -> Load -> Deploy -> Log)
$env:JWT_SECRET="scm-195-runtime-secret-key-2026-secure"
.\ci\pipeline.ps1

# Port-forward for local verification on Kubernetes
kubectl port-forward -n scm-195 svc/service-a 8000:8000 8081:8081
kubectl port-forward -n scm-195 svc/service-b 50051:50051

# Rolling update demonstration
kubectl rollout restart deployment/service-a-195 -n scm-195
kubectl rollout status deployment/service-a-195 -n scm-195
```

## 6. External Code & Libraries
- Built using official FastAPI, gRPC (`grpcio`), PyJWT, and Kubernetes documentation patterns; all application business logic, protobuf contracts, SOAP/WSDL handlers, WebSocket subscription hub, test suites, Dockerfiles, and Kubernetes manifests were authored specifically for assignment `SCM-195`.