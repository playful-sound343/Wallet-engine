param(
    [string]$Host = "http://localhost:8000",
    [int]$Users = 500,
    [int]$SpawnRate = 500,
    [string]$RunTime = "30s"
)

$resultRoot = Join-Path $PSScriptRoot "results"
$resultDir = Join-Path $resultRoot (Get-Date -Format "yyyyMMdd-HHmmss")
New-Item -ItemType Directory -Path $resultDir -Force | Out-Null
$csvPrefix = Join-Path $resultDir "wallet-loadtest"

locust -f (Join-Path $PSScriptRoot "locustfile.py") --host $Host -u $Users -r $SpawnRate --run-time $RunTime --headless --csv $csvPrefix --csv-full-history
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

python (Join-Path $PSScriptRoot "summarize.py") "${csvPrefix}_stats.csv" | Set-Content (Join-Path $resultDir "results.json")
Write-Output "Recorded load-test results in $resultDir"
