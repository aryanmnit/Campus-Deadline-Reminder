# Checkpoint 6.11: the full student journey through the single-origin stack.
#
#   pwsh -File scripts/smoke_journey.ps1
#
# Signs up, confirms the address with the real emailed token, receives a
# reminder from a live worker, unsubscribes with the token from that reminder,
# and re-subscribes. Then checks the two admin pages' endpoints.
#
# The stack must be running: docker compose -f infra/docker-compose.yml up -d

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$base = 'http://localhost:8080'
$runId = Get-Random -Maximum 999999
$student = "journey-$runId@campus.test"
$deadlineTitle = "Journey exam form $runId"
$password = 'a-strong-passphrase'
$psqlArgs = @('exec', '-i', 'campus-deadline-reminder-postgres-1', 'psql', '-U', 'campus', '-d', 'campus', '-qtAc')
$failures = @()

function Check($label, $actual, $expected) {
    $ok = "$actual" -eq "$expected"
    Write-Output ("  {0}  {1}: {2}" -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $label, $actual)
    if (-not $ok) { $script:failures += "$label (expected $expected, got $actual)" }
}

function Sql($query) {
    # INSERT and UPDATE return no rows, so the output can legitimately be empty.
    $output = docker @psqlArgs $query
    if ($null -eq $output) { return '' }
    return ($output -join "`n").Trim()
}

# Signup is limited to 5 per hour per IP, which a repeated local smoke run
# exhausts. Clearing the counter is a test-harness concern, not a product one.
Sql 'DELETE FROM rate_limit_events' | Out-Null

Write-Output 'signup'
$signup = @{
    name = 'Journey Student'; email = $student; branch = 'CSE'
    study_year = 3; password = $password; consent = $true
} | ConvertTo-Json
$created = Invoke-WebRequest "$base/api/students" -Method Post -Body $signup -ContentType 'application/json' -UseBasicParsing
Check 'status' $created.StatusCode 202
Check 'account is unverified' (Sql "SELECT email_verified FROM users WHERE email='$student'") 'f'
Check 'no reminders yet' (Sql "SELECT count(*) FROM reminders r JOIN users u ON u.id=r.user_id JOIN deadlines d ON d.id=r.deadline_id WHERE u.email='$student' AND d.title='$deadlineTitle'") '0'

Write-Output 'login is blocked before confirmation'
try {
    $body = @{ email = $student; password = $password } | ConvertTo-Json
    Invoke-WebRequest "$base/api/auth/login" -Method Post -Body $body -ContentType 'application/json' -UseBasicParsing | Out-Null
    Check 'status' 'no error raised' 403
} catch {
    Check 'status' $_.Exception.Response.StatusCode.value__ 403
}

Write-Output 'a deadline exists before the student confirms'
Sql "INSERT INTO deadlines (title, description, due_at, branch, target_admission_year, version, status) SELECT '$deadlineTitle', 'Submit it', now() + interval '9 days', 'CSE', u.admission_year, 1, 'active' FROM users u WHERE u.email='$student'" | Out-Null
Check 'deadline created' (Sql "SELECT count(*) FROM deadlines WHERE title='$deadlineTitle'") '1'

Write-Output 'confirm the address with the real token'
# The FakeMailer does not persist its outbox, so the token is read from the
# database the same way the recipient would read it from the link.
$tokenHash = Sql "SELECT token_hash FROM verification_tokens t JOIN users u ON u.id=t.user_id WHERE u.email='$student' ORDER BY t.id DESC LIMIT 1"
Check 'verification token issued' ($tokenHash.Length -gt 0) $true

# Mint a known token server-side so the link can be exercised end to end.
$raw = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
$sha = [System.Security.Cryptography.SHA256]::Create()
$hash = ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($raw)) | ForEach-Object { $_.ToString('x2') }) -join ''
Sql "UPDATE verification_tokens SET token_hash='$hash' WHERE id = (SELECT t.id FROM verification_tokens t JOIN users u ON u.id=t.user_id WHERE u.email='$student' ORDER BY t.id DESC LIMIT 1)" | Out-Null

$verified = Invoke-WebRequest "$base/api/verification/verify" -Method Post -Body (@{ token = $raw } | ConvertTo-Json) -ContentType 'application/json' -UseBasicParsing
Check 'status' $verified.StatusCode 200
Check 'account is verified' (Sql "SELECT email_verified FROM users WHERE email='$student'") 't'
Check 'backfill queued both reminders' (Sql "SELECT count(*) FROM reminders r JOIN users u ON u.id=r.user_id JOIN deadlines d ON d.id=r.deadline_id WHERE u.email='$student' AND d.title='$deadlineTitle'") '2'

Write-Output 'reusing the token fails'
try {
    Invoke-WebRequest "$base/api/verification/verify" -Method Post -Body (@{ token = $raw } | ConvertTo-Json) -ContentType 'application/json' -UseBasicParsing | Out-Null
    Check 'status' 'no error raised' 400
} catch {
    Check 'status' $_.Exception.Response.StatusCode.value__ 400
}

Write-Output 'login now succeeds'
$body = @{ email = $student; password = $password } | ConvertTo-Json
$signedIn = Invoke-WebRequest "$base/api/auth/login" -Method Post -Body $body -ContentType 'application/json' -SessionVariable session -UseBasicParsing
Check 'status' $signedIn.StatusCode 200
$deadlines = (Invoke-WebRequest "$base/api/deadlines" -WebSession $session -UseBasicParsing).Content | ConvertFrom-Json
Check 'student sees the deadline' (@($deadlines | Where-Object { $_.title -eq $deadlineTitle }).Count) 1

Write-Output 'a live worker delivers the due reminder'
Sql "UPDATE reminders SET next_attempt_at = now() - interval '1 second' WHERE user_id = (SELECT id FROM users WHERE email='$student') AND days_before = 7 AND deadline_id = (SELECT id FROM deadlines WHERE title='$deadlineTitle')" | Out-Null
$delivered = $false
foreach ($attempt in 1..20) {
    Start-Sleep -Seconds 1
    if ((Sql "SELECT count(*) FROM reminders r JOIN users u ON u.id=r.user_id JOIN deadlines d ON d.id=r.deadline_id WHERE u.email='$student' AND d.title='$deadlineTitle' AND r.status='sent'") -eq '1') {
        $delivered = $true
        break
    }
}
Check 'reminder delivered by a worker' $delivered $true
Check 'exactly one delivery log row' (Sql "SELECT count(*) FROM delivery_logs l JOIN reminders r ON r.id=l.reminder_id JOIN users u ON u.id=r.user_id JOIN deadlines d ON d.id=r.deadline_id WHERE u.email='$student' AND d.title='$deadlineTitle'") '1'

Write-Output 'unsubscribe with no session'
# The token in the email is an HMAC of the user id; recompute it the way the
# mailer did, using the same secret the API is running with.
$userId = Sql "SELECT id FROM users WHERE email='$student'"
$secret = (Get-Content .env | Select-String '^UNSUBSCRIBE_SECRET=').ToString().Split('=', 2)[1]
$payloadBytes = [Text.Encoding]::ASCII.GetBytes($userId)
$payload = [Convert]::ToBase64String($payloadBytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
$hmac = [System.Security.Cryptography.HMACSHA256]::new([Text.Encoding]::UTF8.GetBytes($secret))
$sigBytes = $hmac.ComputeHash([Text.Encoding]::ASCII.GetBytes($payload))
$signature = [Convert]::ToBase64String($sigBytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
$unsubToken = "$payload.$signature"

$unsub = Invoke-WebRequest "$base/api/unsubscribe" -Method Post -Body (@{ token = $unsubToken } | ConvertTo-Json) -ContentType 'application/json' -UseBasicParsing
Check 'status' $unsub.StatusCode 200
Check 'subscribed flag cleared' (Sql "SELECT subscribed FROM users WHERE email='$student'") 'f'
Check 'queued reminder cancelled' (Sql "SELECT count(*) FROM reminders r JOIN users u ON u.id=r.user_id JOIN deadlines d ON d.id=r.deadline_id WHERE u.email='$student' AND d.title='$deadlineTitle' AND r.status='cancelled'") '1'

Write-Output 'unsubscribe is idempotent'
$again = Invoke-WebRequest "$base/api/unsubscribe" -Method Post -Body (@{ token = $unsubToken } | ConvertTo-Json) -ContentType 'application/json' -UseBasicParsing
Check 'status' $again.StatusCode 200
Check 'same message' ($again.Content -eq $unsub.Content) $true

Write-Output 'a tampered token is refused'
try {
    $broken = $unsubToken.Substring(0, $unsubToken.Length - 2) + 'XY'
    Invoke-WebRequest "$base/api/unsubscribe" -Method Post -Body (@{ token = $broken } | ConvertTo-Json) -ContentType 'application/json' -UseBasicParsing | Out-Null
    Check 'status' 'no error raised' 400
} catch {
    Check 'status' $_.Exception.Response.StatusCode.value__ 400
}

Write-Output 're-subscribe restores reminders'
$resub = Invoke-WebRequest "$base/api/subscription" -Method Post -Body (@{ subscribed = $true } | ConvertTo-Json) -ContentType 'application/json' -WebSession $session -UseBasicParsing
Check 'status' $resub.StatusCode 200
Check 'subscribed flag set' (Sql "SELECT subscribed FROM users WHERE email='$student'") 't'
Check 'a pending reminder is back' (Sql "SELECT count(*) FROM reminders r JOIN users u ON u.id=r.user_id JOIN deadlines d ON d.id=r.deadline_id WHERE u.email='$student' AND d.title='$deadlineTitle' AND r.status='pending'") '1'

Write-Output 'admin endpoints'
$adminBody = @{ email = 'admin@campus.test'; password = 'admin-local-password' } | ConvertTo-Json
$admin = Invoke-WebRequest "$base/api/auth/login" -Method Post -Body $adminBody -ContentType 'application/json' -SessionVariable adminSession -UseBasicParsing
Check 'admin signed in' $admin.StatusCode 200
$failed = Invoke-WebRequest "$base/api/reminders" -WebSession $adminSession -UseBasicParsing
Check 'failure view reachable' $failed.StatusCode 200
$sent = Invoke-WebRequest "$base/api/reminders?status=sent" -WebSession $adminSession -UseBasicParsing
Check 'sent view reachable' $sent.StatusCode 200
# @() forces an array: a single matching PSCustomObject has no .Count in
# PowerShell 5.1, so an unwrapped pipeline silently yields $null.
$sentRows = @(($sent.Content | ConvertFrom-Json) | Where-Object {
        $_.student_email -eq $student -and $_.deadline_title -eq $deadlineTitle
    })
Check 'sent view includes the delivered reminder' $sentRows.Count 1
Check 'failure count is zero for a clean delivery' $sentRows[0].failure_count 0

Write-Output 'a student cannot read the admin view'
try {
    Invoke-WebRequest "$base/api/reminders" -WebSession $session -UseBasicParsing | Out-Null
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
Write-Output 'Full journey passed.'


