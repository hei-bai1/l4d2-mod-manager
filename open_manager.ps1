$ErrorActionPreference = "SilentlyContinue"
$deadline = (Get-Date).AddSeconds(15)
do {
    foreach ($port in 8765..8784) {
        try {
            $reply = Invoke-RestMethod -Uri ("http://127.0.0.1:" + $port + "/api/ping") -TimeoutSec 1
            if ($reply.app_id -eq "l4d2-mod-manager") {
                Start-Process ("http://127.0.0.1:" + $port + "/")
                exit 0
            }
        } catch { }
    }
    Start-Sleep -Milliseconds 300
} while ((Get-Date) -lt $deadline)
Write-Host "Manager did not respond on ports 8765-8784."
exit 1
