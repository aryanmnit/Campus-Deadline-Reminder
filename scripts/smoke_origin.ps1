# Checkpoint 5.12: verify the single-origin stack end to end through nginx.
#
#   pwsh -File scripts/smoke_origin.ps1
#
# Proves that the bundle, the API proxy, the SPA fallback and the httpOnly
# session cookie all work from one origin, with no CORS headers anywhere.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$base = 'http://localhost:8080'
$email = 'origin-student@campus.test'
$password = 'a-strong-passphrase'
$failures = @()

function Check($label, $actual, $expected) {
    $ok = "$actual" -eq "$expected"
    Write-Output ("  {0}  {1}: {2}" -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $label, $actual)
    if (-not $ok) { $script:failures += "$label (expected $expected, got $actual)" }
}

Write-Output 'static bundle'
$index = Invoke-WebRequest -Uri "$base/" -UseBasicParsing
Check 'status' $index.StatusCode 200
Check 'contains #root' ($index.Content -match 'id="root"') $true
Check 'references hashed assets' ($index.Content -match '/assets/') $true

Write-Output 'api through the same origin'
$health = Invoke-WebRequest -Uri "$base/api/health" -UseBasicParsing
Check 'status' $health.StatusCode 200
Check 'body' $health.Content '{"message":"ok"}'
Check 'no CORS headers' (@($health.Headers.Keys | Where-Object { $_ -like 'Access-Control*' }).Count) 0

Write-Output 'spa fallback for email-link routes'
foreach ($route in @('/unsubscribe/some-token', '/verify/some-token', '/deadlines')) {
    $page = Invoke-WebRequest -Uri "$base$route" -UseBasicParsing
    Check "serves index for $route" ($page.Content -match 'id="root"') $true
}

Write-Output 'signup'
$signup = @{
    name       = 'Origin Student'
    email      = $email
    branch     = 'CSE'
    study_year = 3
    password   = $password
    consent    = $true
} | ConvertTo-Json
try {
    $created = Invoke-WebRequest -Uri "$base/api/students" -Method Post -Body $signup `
        -ContentType 'application/json' -UseBasicParsing
    Check 'status' $created.StatusCode 202
} catch {
    # 429 means the per-IP signup limit was already spent by an earlier run.
    Check 'status' $_.Exception.Response.StatusCode.value__ 202
}

Write-Output 'verify the address out of band, then sign in'
docker exec campus-deadline-reminder-postgres-1 psql -U campus -d campus -qtc `
    "UPDATE users SET email_verified = true WHERE email = '$email';" | Out-Null

$login = @{ email = $email; password = $password } | ConvertTo-Json
$signedIn = Invoke-WebRequest -Uri "$base/api/auth/login" -Method Post -Body $login `
    -ContentType 'application/json' -SessionVariable session -UseBasicParsing
Check 'status' $signedIn.StatusCode 200

$cookie = $session.Cookies.GetCookies($base) | Where-Object { $_.Name -eq 'session' }
Check 'session cookie present' ($null -ne $cookie) $true
Check 'httpOnly' $cookie.HttpOnly $true
Check 'path' $cookie.Path '/'

Write-Output 'authenticated reads'
$me = Invoke-WebRequest -Uri "$base/api/auth/me" -WebSession $session -UseBasicParsing
$identity = $me.Content | ConvertFrom-Json
Check 'status' $me.StatusCode 200
Check 'role' $identity.role 'student'
Check 'branch' $identity.branch 'CSE'

$deadlines = Invoke-WebRequest -Uri "$base/api/deadlines" -WebSession $session -UseBasicParsing
Check 'deadlines status' $deadlines.StatusCode 200

Write-Output 'admin route is refused for a student session'
try {
    $body = @{ title = 'x'; description = ''; due_at = '2027-06-01T09:00:00Z'; branch = 'CSE'; study_year = 3 } | ConvertTo-Json
    Invoke-WebRequest -Uri "$base/api/deadlines" -Method Post -Body $body `
        -ContentType 'application/json' -WebSession $session -UseBasicParsing | Out-Null
    Check 'status' 'no error raised' 403
} catch {
    Check 'status' $_.Exception.Response.StatusCode.value__ 403
}

Write-Output ''
if ($failures.Count -gt 0) {
    Write-Output "$($failures.Count) check(s) failed:"
    $failures | ForEach-Object { Write-Output "  - $_" }
    exit 1
}
Write-Output 'All single-origin checks passed.'
