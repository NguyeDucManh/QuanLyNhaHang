param([switch]$NoBrowser)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$python = Join-Path $project '.venv/Scripts/python.exe'
$local = 'http://127.0.0.1:8000'
$mutex = [Threading.Mutex]::new($false, 'Local\SmartRestaurantDemoPort8000')
$ownsLock = $false

function Get-LocalHealth {
    $body = curl.exe --noproxy '*' -fs --max-time 3 "$local/healthz/?readiness=tunnel"
    if ($LASTEXITCODE -eq 0 -and $body) {
        try { return ($body | ConvertFrom-Json) } catch { return }
    }
}

function Test-LocalAssets {
    $menu = (curl.exe --noproxy '*' -fs --max-time 6 "$local/menu/") -join "`n"
    foreach ($check in @(
        @{ Pattern = '/static/customer/css/style[^" ]+\.css'; Mime = '^200 text/css(?:;|$)' }
        @{ Pattern = '/static/customer/js/main[^" ]+\.js'; Mime = '^200 (?:text|application)/javascript(?:;|$)' }
        @{ Pattern = '/static/Image/[^"]+'; Mime = '^200 image/' }
    )) {
        $asset = [regex]::Match($menu, $check.Pattern).Value
        if (!$asset) { return $false }
        $mime = curl.exe --noproxy '*' -s --max-time 6 -o NUL -w '%{http_code} %{content_type}' "$local$asset"
        if ($LASTEXITCODE -ne 0 -or $mime -notmatch $check.Mime) { return $false }
    }
    return $true
}

Push-Location -LiteralPath $project
try {
    try { $ownsLock = $mutex.WaitOne([TimeSpan]::FromSeconds(75)) }
    catch [Threading.AbandonedMutexException] { $ownsLock = $true }
    if (!$ownsLock) { throw 'Another demo launcher is checking port 8000.' }
    & $python manage.py verify_local_database
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL LOCAL is unavailable.' }
    Write-Host 'PostgreSQL: ONLINE'
    $health = Get-LocalHealth
    if ($health.status -ne 'ok') {
        $listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
        if (8000 -in $listeners.Port) { throw 'Port 8000 is occupied and Django health is unavailable.' }
        $launcher = Join-Path $PSScriptRoot 'start-local-tunnel.ps1'
        $server = Start-Process powershell.exe -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File',('"' + $launcher + '"')) -WorkingDirectory $project -WindowStyle Hidden -PassThru
        $deadline = (Get-Date).AddSeconds(75)
        do {
            if ($server.HasExited) { throw 'The LOCAL Daphne launcher stopped before Django became available.' }
            Start-Sleep -Milliseconds 700
            $health = Get-LocalHealth
        } while ($health.status -ne 'ok' -and (Get-Date) -lt $deadline)
    }
    if ($health.status -ne 'ok') { throw 'Django LOCAL is unavailable.' }
    Write-Host 'Django/Daphne: ONLINE'
    if (!(Test-LocalAssets)) { throw 'LOCAL menu, CSS, JavaScript or dish image did not pass validation.' }
    Write-Host 'LOCAL assets: ONLINE'
    if (!$NoBrowser) {
        $edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
                  "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") |
            Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
        if (!$edge) { throw 'Microsoft Edge was not found.' }
        $profiles = Join-Path $env:LOCALAPPDATA 'SmartRestaurant\DemoProfiles'
        $roles = [ordered]@{ Admin = '/management/'; Staff = '/staff/'; Customer = '/account/' }
        foreach ($role in $roles.Keys) {
            $profile = Join-Path $profiles "SmartRestaurant_$role"
            $next = [uri]::EscapeDataString($roles[$role])
            Start-Process -FilePath $edge -ArgumentList @("--user-data-dir=`"$profile`"", '--new-window',
                '--no-first-run', "$local/login/?next=$next")
        }
        Write-Host 'DEMO LOCAL: three independent Edge windows. Sign in manually.'
    }
    $gateway = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    if ($health.instance -and 8001 -in $gateway.Port) { Write-Host 'Gateway: listening on port 8001' }
    else { Write-Host 'Gateway: unavailable' }
    $origin = $health.qr_origin
    if ($origin -match '^https://[a-z0-9-]+\.ngrok-free\.(dev|app)$') {
        $remote = curl.exe -fs --max-time 5 "$origin/healthz/?readiness=tunnel"
        $public = $null
        if ($LASTEXITCODE -eq 0 -and $remote) {
            try { $public = $remote | ConvertFrom-Json } catch { $public = $null }
        }
        if ($public.status -eq 'ok' -and $public.instance -eq $health.instance -and $public.qr_origin -eq $origin) {
            Write-Host "Ngrok: ONLINE. Public QR: $origin"
            Write-Host 'Public browser assets: verify from Camera on the phone after accepting the ngrok warning.'
        } else { Write-Warning "Ngrok or public QR unavailable: $origin. LOCAL is ready." }
    } else { Write-Warning 'Ngrok public QR is unavailable. LOCAL is ready.' }
} finally {
    Pop-Location
    if ($ownsLock) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
