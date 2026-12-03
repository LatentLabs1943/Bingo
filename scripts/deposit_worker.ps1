param(
    [ValidateSet('start', 'stop', 'status')][string]$Action = 'status',
    [string]$EnvFile = '.env.worker.production.local'
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$artifactsPath = Join-Path $projectRoot 'artifacts'
$recordPath = Join-Path $artifactsPath 'deposit-worker-process.json'
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$environmentPath = [IO.Path]::GetFullPath((Join-Path $projectRoot $EnvFile))
if (-not $environmentPath.StartsWith($projectRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'The worker environment file must be inside this project.'
}
$running = $null
if (Test-Path -LiteralPath $recordPath) {
    $record = Get-Content -LiteralPath $recordPath -Raw | ConvertFrom-Json
    $workerProcessId = [int]$record.process_id
    $candidate = Get-CimInstance Win32_Process -Filter "ProcessId = $workerProcessId"
    if ($candidate -and $candidate.ExecutablePath -eq $pythonPath -and
        $candidate.CommandLine.Contains('bingo.deposit_worker') -and $candidate.CommandLine.Contains($environmentPath)) {
        $running = $candidate
    }
}
if ($Action -eq 'stop') {
    if ($running) {
        foreach ($child in (Get-CimInstance Win32_Process -Filter "ParentProcessId = $($running.ProcessId)")) {
            if ($child.CommandLine -and $child.CommandLine.Contains('bingo.deposit_worker') -and $child.CommandLine.Contains($environmentPath)) {
                Stop-Process -Id $child.ProcessId
            }
        }
        Stop-Process -Id $running.ProcessId -ErrorAction SilentlyContinue
        Write-Output 'Receipt worker stopped. Queued deposits are retained.'
    }
    else { Write-Output 'Receipt worker is not running.' }
    if (Test-Path -LiteralPath $recordPath) { Remove-Item -LiteralPath $recordPath }
    exit
}
if ($Action -eq 'start' -and -not $running) {
    if (-not (Test-Path -LiteralPath $environmentPath)) { throw 'The private worker environment file does not exist.' }
    New-Item -ItemType Directory -Path $artifactsPath -Force | Out-Null
    $workerArguments = @('-m', 'bingo.deposit_worker', '--env-file', ('"' + $environmentPath + '"'), '--apply', '--watch')
    $process = Start-Process -FilePath $pythonPath -ArgumentList $workerArguments -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $artifactsPath 'deposit-worker.log') -RedirectStandardError (Join-Path $artifactsPath 'deposit-worker-error.log')
    @{ process_id = $process.Id; started = [DateTime]::UtcNow.ToString('o') } | ConvertTo-Json | Set-Content -LiteralPath $recordPath
    Write-Output "Receipt worker started (process $($process.Id))."
} elseif ($running) {
    Write-Output "Receipt worker is running (process $($running.ProcessId))."
} else {
    Write-Output 'Receipt worker is not running.'
}
