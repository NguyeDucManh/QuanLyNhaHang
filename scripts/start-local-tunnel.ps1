param(
    [ValidatePattern('^[a-z0-9-]+\.(ngrok-free\.(dev|app)|trycloudflare\.com)$')]
    [string]$Hostname,
    [ValidateRange(1024, 65535)]
    [int]$LocalPort = 8000,
    [switch]$Publish,
    [switch]$CloudflareQuick,
    [switch]$QrAutoConfirm,
    [switch]$ManualKitchen
)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$python = Join-Path $project '.venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath $python)) { throw 'Python was not found in .venv.' }
if (!$CloudflareQuick -and $Hostname -notmatch '^[a-z0-9-]+\.ngrok-free\.(dev|app)$') { throw 'Specify the assigned ngrok hostname.' }
if ($QrAutoConfirm -and !$CloudflareQuick) { throw 'QR auto-confirm in this launcher requires Cloudflare Quick demo mode.' }
if ($Publish -and !$CloudflareQuick) { $ngrok = Get-Command ngrok -CommandType Application }
$listeners = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
if ($LocalPort -eq 8001) { throw 'Port 8001 is reserved for the loopback tunnel gateway.' }
foreach ($port in $LocalPort, 8001) {
    if ($port -in $listeners.Port) {
        throw "Port $port is already in use. Stop the current Django session first."
    }
}
$previous = @{}
$agent = $null
$server = $null
$kitchenWorker = $null
$agentErrors = Join-Path ([IO.Path]::GetTempPath()) ("smart-restaurant-tunnel-" + [guid]::NewGuid().ToString('N') + ".log")
function Get-QuickHostname {
    $raw = curl.exe --noproxy '*' -s --max-time 2 'http://127.0.0.1:20241/quicktunnel'
    if (!$raw) { return }
    try { $name = ($raw | ConvertFrom-Json -ErrorAction Stop).hostname } catch { return }
    if ($name -cmatch '^[a-z0-9-]+\.trycloudflare\.com$') { return $name }
}
Push-Location -LiteralPath $project
try {
    if ($CloudflareQuick) {
        $Publish = $true
        $discovered = Get-QuickHostname
        if ($discovered) { $Hostname = $discovered }
        if (!$discovered) {
            $cloudflared = (Get-Command cloudflared -CommandType Application -ErrorAction SilentlyContinue).Source
            if (!$cloudflared) {
                $cloudflared = @("${env:ProgramFiles(x86)}\cloudflared\cloudflared.exe","$env:ProgramFiles\cloudflared\cloudflared.exe") |
                    Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
            }
            if (!$cloudflared) { throw 'Install cloudflared with: winget install --id Cloudflare.cloudflared --exact' }
            $agent = Start-Process -FilePath $cloudflared -ArgumentList @('tunnel','--metrics','127.0.0.1:20241','--url','http://127.0.0.1:8001') -WorkingDirectory $project -WindowStyle Hidden -RedirectStandardError $agentErrors -PassThru
            $deadline = (Get-Date).AddSeconds(45)
            do {
                if ($agent.HasExited) { throw 'Cloudflare Quick Tunnel exited before assigning a hostname.' }
                $discovered = Get-QuickHostname
                if (!$discovered) { Start-Sleep -Milliseconds 500 }
            } until ($discovered -or (Get-Date) -ge $deadline)
            if (!$discovered) { throw 'Cloudflare Quick Tunnel did not assign a hostname.' }
            $Hostname = $discovered
        }
    }
    $settings = @{
        DJANGO_TUNNEL_HOST = $Hostname
        DJANGO_DEBUG = 'false'
        DJANGO_LOCAL_PORT = "$LocalPort"
        TABLE_QR_BASE_URL = "https://$Hostname"
        SEO_SITE_URL = "https://$Hostname"
        SEO_INDEXING_ENABLED = 'false'
    }
    if ($CloudflareQuick) {
        $settings.TABLE_QR_PUBLIC_FLOOR = 'true'
        $settings.TABLE_QR_AUTO_CONFIRM = 'true'
        $settings.KITCHEN_AUTO_COMPLETE = if ($ManualKitchen) { 'false' } else { 'true' }
    } else {
        $settings.STRIPE_PUBLIC_BASE_URL = "https://$Hostname"
    }
    $lanAddresses = [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() |
        Where-Object { $_.OperationalStatus -eq 'Up' } |
        ForEach-Object { $_.GetIPProperties() } |
        Where-Object { $_.GatewayAddresses.Count -gt 0 } |
        ForEach-Object { $_.UnicastAddresses } |
        Where-Object { $_.Address.AddressFamily -eq 'InterNetwork' } |
        ForEach-Object { $_.Address.IPAddressToString }
    $settings.DJANGO_EXTRA_ALLOWED_HOSTS = (@($env:DJANGO_EXTRA_ALLOWED_HOSTS) + @($lanAddresses) |
        Where-Object { $_ }) -join ','
    foreach ($key in $settings.Keys) {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, $settings[$key], 'Process')
    }
    & $python manage.py verify_local_database
    if ($LASTEXITCODE -ne 0) { throw 'Django must use the main local PostgreSQL database smart_restaurant.' }
    & $python manage.py check
    if ($LASTEXITCODE -ne 0) { throw 'Django system checks failed.' }
    & $python manage.py collectstatic --noinput --verbosity 0
    if ($LASTEXITCODE -ne 0) { throw 'Collecting static assets failed.' }
    $privateAddress = if ($CloudflareQuick) { '127.0.0.1' } else { '0.0.0.0' }
    $arguments = @('-m','daphne','--verbosity','0','-e',("tcp:${LocalPort}:interface=$privateAddress"),'-e','tcp:8001:interface=127.0.0.1','restaurant_system.asgi:application')
    if (!$Publish) {
        & $python @arguments
        exit $LASTEXITCODE
    }
    $server = Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $project -WindowStyle Hidden -PassThru
    if ($CloudflareQuick -and !$ManualKitchen) {
        $kitchenWorker = Start-Process -FilePath $python -ArgumentList @('manage.py','run_kitchen_demo') -WorkingDirectory $project -WindowStyle Hidden -PassThru
    }
        $healthPath = if ($CloudflareQuick) { 'healthz/?readiness=1' } else { 'healthz/' }
        $localHealth = $null
        $deadline = (Get-Date).AddSeconds(30)
        do {
            if ($server.HasExited) { throw 'Daphne failed to start.' }
            $ready = curl.exe --noproxy '*' -s -f --max-time 2 "http://127.0.0.1:$LocalPort/$healthPath"
            if ($LASTEXITCODE -eq 0 -and $ready) {
                try { $localHealth = $ready | ConvertFrom-Json } catch { $localHealth = $null }
                if ($localHealth.status -eq 'ok') { break }
            }
            Start-Sleep -Milliseconds 500
        } while ((Get-Date) -lt $deadline)
        if ($localHealth.status -ne 'ok') { throw 'Django or PostgreSQL is unavailable.' }
        if ($CloudflareQuick -and (!$localHealth.instance -or $localHealth.qr_auto_confirm -ne $true)) {
            throw 'QR Auto Confirm is not enabled in the running Django process.'
        }
        Write-Host "Local: http://127.0.0.1:$LocalPort/"
        Write-Host "Public QR: https://$Hostname/"
        if (!$CloudflareQuick) {
            $agent = Start-Process -FilePath $ngrok.Source -ArgumentList @('http','http://127.0.0.1:8001',"--url=https://$Hostname",'--inspect=false') -WorkingDirectory $project -WindowStyle Hidden -RedirectStandardError $agentErrors -PassThru
        }
        $origin = [uri]"https://$Hostname/"
        # Probe the upstream response. Browsers on ngrok Free accept Visit Site separately.
        $probe = if (!$CloudflareQuick) { @('-H','ngrok-skip-browser-warning: 1') } else { @() }
        $deadline = (Get-Date).AddSeconds(45)
        $assetsReady = $false
        do {
            $menu = (curl.exe -s --max-time 4 @probe ([uri]::new($origin, 'menu/').AbsoluteUri)) -join "`n"
            $checks = @(
                @{ Pattern = '/static/customer/css/style[^" ]+\.css'; Mime = '^200 text/css(?:;|$)' }
                @{ Pattern = '/static/customer/js/main[^" ]+\.js'; Mime = '^200 (?:text|application)/javascript(?:;|$)' }
                @{ Pattern = '/static/Image/[^"]+'; Mime = '^200 image/' }
            )
            $assetsReady = $true
            if ($CloudflareQuick) {
                $rawHealth = curl.exe -s -f --max-time 5 ([uri]::new($origin, $healthPath).AbsoluteUri)
                $publicHealth = $null
                if ($LASTEXITCODE -eq 0 -and $rawHealth) {
                    try { $publicHealth = $rawHealth | ConvertFrom-Json } catch { $publicHealth = $null }
                }
                $assetsReady = $publicHealth.status -eq 'ok' -and $publicHealth.qr_auto_confirm -eq $true -and
                    $publicHealth.instance -eq $localHealth.instance
            }
            foreach ($check in $checks) {
                if (!$assetsReady) { break }
                $path = [regex]::Match($menu, $check.Pattern).Value
                if (!$path) { $assetsReady = $false; break }
                $response = curl.exe -s --max-time 5 @probe -o NUL -w '%{http_code} %{content_type}' ([uri]::new($origin, $path).AbsoluteUri)
                if ($LASTEXITCODE -ne 0 -or $response -notmatch $check.Mime) { $assetsReady = $false; break }
            }
            if (!$assetsReady -and !$agent.HasExited) { Start-Sleep -Seconds 2 }
        } while (!$assetsReady -and !$agent.HasExited -and (Get-Date) -lt $deadline)
        if ($assetsReady) {
            if ($CloudflareQuick) {
                Write-Host 'PostgreSQL: ONLINE'
                Write-Host 'Django: ONLINE'
                Write-Host 'Public Gateway: ONLINE (Cloudflare reached the same Daphne instance)'
                Write-Host 'Cloudflare: ONLINE'
                Write-Host 'QR Auto Confirm: ENABLED'
                if ($ManualKitchen) { Write-Host 'Kitchen Automation: DISABLED' }
                else {
                    if ($kitchenWorker.HasExited -or !$localHealth.kitchen_automation) { throw 'Kitchen demo worker unavailable.' }
                    Write-Host "Kitchen Automation: ENABLED - $($localHealth.kitchen_seconds) seconds"
                    Write-Host 'Kitchen Worker: RUNNING'
                }
                Write-Host "Public QR URL: $origin"
            }
            Write-Host 'READY: public menu, CSS, JavaScript and a dish image returned the expected HTTP status and MIME types.'
        } elseif (!$agent.HasExited) {
            Write-Warning 'Public assets did not pass the HTTPS check. Django and the tunnel are still running for diagnosis.'
        }
        while (!$agent -or !$agent.WaitForExit(500)) {
            if ($server.HasExited) { throw 'Daphne stopped. The public endpoint will be closed.' }
            if ($kitchenWorker -and $kitchenWorker.HasExited) { throw 'Kitchen demo worker stopped.' }
            if (!$agent) {
                Start-Sleep -Milliseconds 500
                if ((Get-QuickHostname) -ne $Hostname) { throw 'The adopted Cloudflare Quick Tunnel stopped or changed hostname.' }
            }
        }
        if ($agent.ExitCode -ne 0) {
            $details = Get-Content -LiteralPath $agentErrors -Raw
            throw "Tunnel agent exited. $details"
        }
} finally {
        if ($kitchenWorker -and !$kitchenWorker.HasExited) {
            taskkill.exe /PID $kitchenWorker.Id /T /F | Out-Null
        }
        if ($agent -and !$agent.HasExited) {
            taskkill.exe /PID $agent.Id /T /F | Out-Null
        }
        if ($server -and !$server.HasExited) {
            taskkill.exe /PID $server.Id /T /F | Out-Null
        }
        if (Test-Path -LiteralPath $agentErrors) {
            Remove-Item -LiteralPath $agentErrors
        }
    foreach ($key in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($key, $previous[$key], 'Process')
    }
    Pop-Location
}
