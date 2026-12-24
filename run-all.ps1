$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
Set-Location $root

if (-not (Test-Path ".\set-jwt.ps1")) {
    Write-Host "ERROR: set-jwt.ps1 not found." -ForegroundColor Red
    exit 1
}
.\set-jwt.ps1

$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "ERROR: .venv not found at $py" -ForegroundColor Red
    exit 1
}

function Stop-PortListener([int]$Port) {
    $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    foreach ($c in $conns) {
        if ($c.OwningProcess -gt 0) {
            $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
            if ($p -and $p.ProcessName -like "python*") {
                Write-Host "Stopping old process on port $Port (PID $($p.Id))..." -ForegroundColor DarkYellow
                Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

function Test-LocalPort([int]$Port) {
    foreach ($addr in @("127.0.0.1", "::1")) {
        $tcp = New-Object System.Net.Sockets.TcpClient
        try {
            $tcp.Connect($addr, $Port)
            return $true
        } catch {
        } finally {
            $tcp.Dispose()
        }
    }
    return $false
}

function Wait-Port([int]$Port, [int]$TimeoutSec = 15) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        if (Test-LocalPort $Port) { return $true }
        Start-Sleep -Milliseconds 400
    }
    return $false
}

Stop-PortListener 50051
Stop-PortListener 8000
Stop-PortListener 8081
Start-Sleep -Milliseconds 500

Write-Host "`n[1/4] Starting Service B (gRPC :50051)..." -ForegroundColor Cyan
Start-Process powershell.exe -WorkingDirectory $root -ArgumentList "-NoExit -Command & .\.venv\Scripts\python.exe service-b\server.py"
if (-not (Wait-Port 50051)) {
    Write-Host "ERROR: Service B did not open port 50051. Check the Service B window." -ForegroundColor Red
    exit 1
}
Write-Host "Service B is UP on :50051" -ForegroundColor Green

Write-Host "`n[2/4] Starting Service A (REST/WS :8000 & SOAP :8081)..." -ForegroundColor Cyan
Start-Process powershell.exe -WorkingDirectory $root -ArgumentList "-NoExit -Command & .\.venv\Scripts\python.exe service-a\app.py"
if (-not ((Wait-Port 8000) -and (Wait-Port 8081))) {
    Write-Host "ERROR: Service A did not open ports 8000/8081. Check the Service A window." -ForegroundColor Red
    exit 1
}
Write-Host "Service A is UP on :8000 (REST/WS/Swagger) and :8081 (SOAP)" -ForegroundColor Green

Write-Host "`n[3/4] Generating fresh JWT tokens..." -ForegroundColor Cyan
& $py scripts\generate_tokens.py

Write-Host "`n[4/4] Running full test suite (tests/test_all.py)..." -ForegroundColor Cyan
& $py tests\test_all.py
if ($LASTEXITCODE -eq 0) {
    Write-Host "`nALL TESTS PASSED!" -ForegroundColor Green
} else {
    Write-Host "`nSome tests failed (exit code $LASTEXITCODE) - check the output above." -ForegroundColor Yellow
}

Write-Host "`nOpening Swagger UI: http://localhost:8000/docs" -ForegroundColor Green
Start-Process "http://localhost:8000/docs"
