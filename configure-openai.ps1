$key = Read-Host "Paste a NEW OpenAI API key"
if ([string]::IsNullOrWhiteSpace($key)) {
    Write-Error "API key cannot be empty."
    exit 1
}

$adminUsername = Read-Host "Choose an admin username"
$securePassword = Read-Host "Choose an admin password" -AsSecureString
$credential = New-Object System.Management.Automation.PSCredential($adminUsername, $securePassword)
$adminPassword = $credential.GetNetworkCredential().Password
if ([string]::IsNullOrWhiteSpace($adminUsername) -or [string]::IsNullOrWhiteSpace($adminPassword)) {
    Write-Error "Admin username and password cannot be empty."
    exit 1
}
if ($adminUsername -eq "admin" -and $adminPassword -eq "admin") {
    Write-Error "The default admin/admin credentials are not allowed."
    exit 1
}

$content = @"
ADMIN_USERNAME=$adminUsername
ADMIN_PASSWORD=$adminPassword
DATABASE_PATH=data/experiment.db
OPENAI_API_KEY=$key
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL=gpt-5.4-mini-2026-03-17
OPENAI_REASONING_EFFORT=low
AI_MAX_OUTPUT_TOKENS=4096
AI_SENTENCE_DELAY_SECONDS=0.8
DISCUSSION_DURATION_SECONDS=900
FRONTEND_ORIGIN=http://localhost:5173
COOKIE_SECURE=false
ADMIN_SESSION_SECONDS=28800
PARTICIPANT_SESSION_SECONDS=86400
"@

$path = Join-Path $PSScriptRoot "backend\.env"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($path, $content, $utf8NoBom)
Write-Host "Saved OpenAI configuration to backend\.env."
Write-Host "Close the running backend/frontend windows, then run .\start-dev.bat or .\start-lan.bat again."
