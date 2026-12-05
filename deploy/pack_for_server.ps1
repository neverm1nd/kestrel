# Packs what is NOT in git for the server: the data folder, .env and the Kite API key files.
# The code itself comes from git. Run in PowerShell from D:\ZerodhaTrading\systematic-trading:
#   powershell -ExecutionPolicy Bypass -File deploy\pack_for_server.ps1
# Output: D:\ZerodhaTrading\kestrel_bundle.tgz  (contains secrets: keep it private, delete it after the move)
$Root = "D:\ZerodhaTrading"
$Out = Join-Path $Root "kestrel_bundle.tgz"
foreach ($f in @("APIKey.txt", "APISecret.txt", "systematic-trading\.env")) {
    if (-not (Test-Path (Join-Path $Root $f))) { Write-Host "Missing $f - stopping."; exit 1 }
}
tar -czf $Out -C $Root `
    --exclude="*.bak*" --exclude="events.csv" --exclude="baselines.csv" `
    --exclude="kite_token.json" --exclude="heartbeat.json" `
    systematic-trading/data systematic-trading/.env APIKey.txt APISecret.txt
if ($LASTEXITCODE -ne 0) { Write-Host "tar failed."; exit 1 }
$mb = [math]::Round((Get-Item $Out).Length / 1MB, 1)
Write-Host "Created $Out ($mb MB). It contains your API keys and .env: copy it to the server, then delete it."
