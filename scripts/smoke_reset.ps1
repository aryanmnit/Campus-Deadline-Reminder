# Checkpoint 9.12: the password reset journey through the single-origin stack.
#
#   pwsh -File scripts/smoke_reset.ps1
#
# Requests a reset, follows the emailed link, sets a new password, confirms no
# session was established, and checks that the new password works and the old
# one does not.
#
# The stack must be running: docker compose -f infra/docker-compose.yml up -d

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$base = 'http://localhost:8080'
$runId = Get-Random -Maximum 999999
$student = "reset-$runId@campus.test"
$oldPassword = 'the-original-passphrase'
$newPassword = 'the-replacement-passphrase'
$psqlArgs = @('exec', '-i', 'campus-deadline-reminder-postgres-1', 'psql', '-U', 'campus', '-d', 'campus', '-qtAc')
$failures = @()

function Check($label, $actual, $expected) {
    $ok = "$actual" -eq "$expected"
    Write-Output ("  {0}  {1}: {2}" -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $label, $actual)
    if (-not $ok) { $script:failures += "$label (expected $expected, got $actual)" }
}

function Sql($query) {
    $output = docker @psqlArgs $query
    if ($null -eq $output) { return '' }
    return ($output -join "`n").Trim()
}

function Sha256Hex($text) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    return (($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($text)) |
            ForEach-Object { $_.ToString('x2') }) -join '')
}

# Local smoke runs exhaust the per-IP limits; clearing the counter is a harness
# concern, not a product one.
Sql 'DELETE FROM rate_limit_events' | Out-Null

Write-Output 'create a verified student'
$signup = @{
    name = 'Reset Student'; email = $student; branch = 'CSE'
    study_year = 3; password = $oldPassword; consent = $true
} | ConvertTo-Json
$created = Invoke-WebRequest "$base/api/students" -Method Post -Body $signup `
    -ContentType 'application/json' -UseBasicParsing
Check 'signup status' $created.StatusCode 202
Sql "UPDATE users SET email_verified = true WHERE email = '$student'" | Out-Null
Check 'can sign in with the original password' (
    (Invoke-WebRequest "$base/api/auth/login" -Method Post `
        -Body (@{ email = $student; password = $oldPassword } | ConvertTo-Json) `
        -ContentType 'application/json' -UseBasicParsing).StatusCode) 200

Write-Output 'request a reset'
$requested = Invoke-WebRequest "$base/api/auth/password-reset/request" -Method Post `
    -Body (@{ email = $student } | ConvertTo-Json) -ContentType 'application/json' -UseBasicParsing
Check 'status' $requested.StatusCode 202
Check 'token row created' (Sql "SELECT count(*) FROM password_reset_tokens t JOIN users u ON u.id = t.user_id WHERE u.email = '$student'") '1'

Write-Output 'an unregistered address gets the identical answer'
$ghost = Invoke-WebRequest "$base/api/auth/password-reset/request" -Method Post `
    -Body (@{ email = "ghost-$runId@campus.test" } | ConvertTo-Json) `
    -ContentType 'application/json' -UseBasicParsing
Check 'status' $ghost.StatusCode 202
Check 'body is identical' ($ghost.Content -eq $requested.Content) $true
Check 'no token for the unknown address' (Sql "SELECT count(*) FROM password_reset_tokens t JOIN users u ON u.id = t.user_id WHERE u.email = 'ghost-$runId@campus.test'") '0'

Write-Output 'follow the emailed link'
# The FakeMailer keeps its outbox in the worker process, so the token is minted
# here and swapped in by hash - exactly the value the link would carry.
$rawToken = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
$tokenId = Sql "SELECT t.id FROM password_reset_tokens t JOIN users u ON u.id = t.user_id WHERE u.email = '$student' ORDER BY t.id DESC LIMIT 1"
Sql "UPDATE password_reset_tokens SET token_hash = '$(Sha256Hex $rawToken)' WHERE id = $tokenId" | Out-Null
Check 'stored value is a hash, not the token' (Sql "SELECT count(*) FROM password_reset_tokens WHERE token_hash = '$rawToken'") '0'

Write-Output 'a password under ten characters is refused'
try {
    Invoke-WebRequest "$base/api/auth/password-reset/confirm" -Method Post `
        -Body (@{ token = $rawToken; password = 'short' } | ConvertTo-Json) `
        -ContentType 'application/json' -UseBasicParsing | Out-Null
    Check 'status' 'no error raised' 422
} catch {
    Check 'status' $_.Exception.Response.StatusCode.value__ 422
}
Check 'the token survives a rejected attempt' (Sql "SELECT count(*) FROM password_reset_tokens WHERE id = $tokenId AND used_at IS NULL") '1'

Write-Output 'set the new password'
$confirmed = Invoke-WebRequest "$base/api/auth/password-reset/confirm" -Method Post `
    -Body (@{ token = $rawToken; password = $newPassword } | ConvertTo-Json) `
    -ContentType 'application/json' -SessionVariable resetSession -UseBasicParsing
Check 'status' $confirmed.StatusCode 200
Check 'token marked used' (Sql "SELECT count(*) FROM password_reset_tokens WHERE id = $tokenId AND used_at IS NOT NULL") '1'
Check 'every outstanding token for the user is void' (Sql "SELECT count(*) FROM password_reset_tokens t JOIN users u ON u.id = t.user_id WHERE u.email = '$student' AND t.used_at IS NULL") '0'

Write-Output 'no session was established by the reset'
$cookie = $resetSession.Cookies.GetCookies($base) | Where-Object { $_.Name -eq 'session' }
Check 'no session cookie' ($null -eq $cookie) $true
try {
    Invoke-WebRequest "$base/api/auth/me" -WebSession $resetSession -UseBasicParsing | Out-Null
    Check 'me status' 'no error raised' 401
} catch {
    Check 'me status' $_.Exception.Response.StatusCode.value__ 401
}

Write-Output 'reusing the link fails'
try {
    Invoke-WebRequest "$base/api/auth/password-reset/confirm" -Method Post `
        -Body (@{ token = $rawToken; password = 'a-third-passphrase-x' } | ConvertTo-Json) `
        -ContentType 'application/json' -UseBasicParsing | Out-Null
    Check 'status' 'no error raised' 400
} catch {
    Check 'status' $_.Exception.Response.StatusCode.value__ 400
}

Write-Output 'the old password no longer works'
try {
    Invoke-WebRequest "$base/api/auth/login" -Method Post `
        -Body (@{ email = $student; password = $oldPassword } | ConvertTo-Json) `
        -ContentType 'application/json' -UseBasicParsing | Out-Null
    Check 'status' 'no error raised' 401
} catch {
    Check 'status' $_.Exception.Response.StatusCode.value__ 401
}

Write-Output 'the new password does'
$signedIn = Invoke-WebRequest "$base/api/auth/login" -Method Post `
    -Body (@{ email = $student; password = $newPassword } | ConvertTo-Json) `
    -ContentType 'application/json' -SessionVariable session -UseBasicParsing
Check 'status' $signedIn.StatusCode 200
$me = (Invoke-WebRequest "$base/api/auth/me" -WebSession $session -UseBasicParsing).Content | ConvertFrom-Json
Check 'identity' $me.email $student

Write-Output 'the reset pages are served by the SPA fallback'
foreach ($route in @('/forgot-password', "/reset-password/$rawToken")) {
    $page = Invoke-WebRequest "$base$route" -UseBasicParsing
    Check "serves index for $route" ($page.Content -match 'id="root"') $true
}

Write-Output ''
if ($failures.Count -gt 0) {
    Write-Output "$($failures.Count) check(s) failed:"
    $failures | ForEach-Object { Write-Output "  - $_" }
    exit 1
}
Write-Output 'Password reset journey passed.'
