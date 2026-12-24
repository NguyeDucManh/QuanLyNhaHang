param(
    [string]$Hostname,
    [ValidateRange(1024, 65535)]
    [int]$LocalPort = 8000,
    [switch]$Publish,
    [switch]$CloudflareQuick,
    [switch]$CloudflareNamed,
    [switch]$QrAutoConfirm,
    [switch]$ManualKitchen
)

$ErrorActionPreference = 'Stop'
if ($CloudflareNamed -and $CloudflareQuick) { throw 'Select one Cloudflare Tunnel mode.' }
$useCloudflare = $CloudflareNamed -or $CloudflareQuick
if ($CloudflareNamed) {
    $Publish = $true
    $Hostname = $env:SMART_RESTAURANT_CLOUDFLARE_HOST
    if (!$Hostname -or $Hostname -cnotmatch '^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$' -or
        $Hostname -match '(?:^|\.)(?:trycloudflare\.com|ngrok-free\.(?:dev|app))$') {
        throw 'Set SMART_RESTAURANT_CLOUDFLARE_HOST to the stable published Cloudflare hostname.'
    }
    if (!$env:TUNNEL_TOKEN -and (!$env:TUNNEL_TOKEN_FILE -or !(Test-Path -LiteralPath $env:TUNNEL_TOKEN_FILE -PathType Leaf))) {
        throw 'Configure TUNNEL_TOKEN or a valid TUNNEL_TOKEN_FILE before starting the named tunnel.'
    }
}
$project = Split-Path -Parent $PSScriptRoot
$python = Join-Path $project '.venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath $python)) { throw 'Python was not found in .venv.' }
if (!$useCloudflare -and !$Hostname) {
    Push-Location -LiteralPath $project
    try {
        $configured = & $python manage.py shell -c "from django.conf import settings; print(settings.TABLE_QR_BASE_URL)"
        if ($LASTEXITCODE -ne 0) { throw 'Could not read TABLE_QR_BASE_URL.' }
        $qrOrigin = $configured | Where-Object { $_ -match '^https://[a-z0-9-]+\.ngrok-free\.(dev|app)/?$' } | Select-Object -Last 1
        if ($qrOrigin) { $Hostname = ([uri]$qrOrigin).Host }
    } finally { Pop-Location }
}
if (!$useCloudflare -and $Hostname -notmatch '^[a-z0-9-]+\.ngrok-free\.(dev|app)$') { throw 'Set TABLE_QR_BASE_URL to your assigned ngrok HTTPS origin in .env.' }
if ($QrAutoConfirm -and !$CloudflareQuick) { throw 'QR auto-confirm in this launcher requires Cloudflare Quick demo mode.' }
if ($Publish -and !$useCloudflare) {
    $ngrok = Get-Command ngrok -CommandType Application -ErrorAction SilentlyContinue
}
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
function Get-NgrokEndpoints {
    $raw = curl.exe --noproxy '*' -s -f --max-time 2 'http://127.0.0.1:4040/api/tunnels'
    if ($LASTEXITCODE -ne 0 -or !$raw) { return }
    try { ($raw | ConvertFrom-Json -ErrorAction Stop).tunnels } catch { return }
}
function Test-ExpectedNgrokEndpoint($endpoint) {
    $endpoint.public_url -eq "https://$Hostname" -and
        $endpoint.config.addr -eq 'http://127.0.0.1:8001'
}
function Start-LocalPostgres {
    $service = Get-Service -Name 'postgresql-x64-18' -ErrorAction SilentlyContinue
    if ($service -and $service.Status -eq 'Stopped') {
        try {
            Start-Service -Name $service.Name -ErrorAction Stop
        } catch {
            Write-Host 'Windows requires approval to start the PostgreSQL service.'
            $starter = Start-Process -FilePath 'sc.exe' -ArgumentList @('start', $service.Name) -Verb RunAs -WindowStyle Hidden -Wait -PassThru
            if ($starter.ExitCode -ne 0) { throw 'The PostgreSQL service could not be started.' }
        }
    }
    if ($service) { $service.WaitForStatus('Running', [TimeSpan]::FromSeconds(20)) }
    $deadline = (Get-Date).AddSeconds(20)
    do {
        & $python manage.py verify_local_database
        if ($LASTEXITCODE -eq 0) { return }
        Start-Sleep -Seconds 1
    } while ((Get-Date) -lt $deadline)
    throw 'Django could not connect to the local PostgreSQL database smart_restaurant.'
}
Push-Location -LiteralPath $project
try {
    Start-LocalPostgres
    $adoptedNgrok = $false
    if ($Publish -or $CloudflareQuick) {
        $existingNgrok = @(Get-NgrokEndpoints)
        $existingQuick = Get-QuickHostname
        if ($useCloudflare -and ($existingNgrok.Count -or (Get-Process ngrok -ErrorAction SilentlyContinue))) {
            throw 'Ngrok is running. Close that tunnel before selecting Cloudflare.'
        }
        if (!$useCloudflare -and ($existingQuick -or (Get-Process cloudflared -ErrorAction SilentlyContinue))) {
            throw 'Cloudflare is running. Close that tunnel before selecting Ngrok.'
        }
        if (!$useCloudflare -and $existingNgrok.Count) {
            if ($existingNgrok.Count -ne 1 -or !(Test-ExpectedNgrokEndpoint $existingNgrok[0])) {
                throw 'An existing ngrok endpoint uses a different hostname or upstream. Close it before starting Smart Restaurant.'
            }
            $adoptedNgrok = $true
        } elseif (!$useCloudflare -and (Get-Process ngrok -ErrorAction SilentlyContinue)) {
            throw 'An ngrok agent is running but its local endpoint could not be verified. Close it before restarting.'
        }
    }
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
            $agent = Start-Process -FilePath $cloudflared -ArgumentList @('tunnel','--protocol','http2','--metrics','127.0.0.1:20241','--url','http://127.0.0.1:8001') -WorkingDirectory $project -WindowStyle Hidden -RedirectStandardError $agentErrors -PassThru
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
        DJANGO_CLOUDFLARE_NAMED = if ($CloudflareNamed) { 'true' } else { 'false' }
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
    & $python manage.py check
    if ($LASTEXITCODE -ne 0) { throw 'Django system checks failed.' }
    & $python manage.py collectstatic --noinput --verbosity 0
    if ($LASTEXITCODE -ne 0) { throw 'Collecting static assets failed.' }
    $privateAddress = '127.0.0.1'
    $arguments = @('-m','daphne','--verbosity','0','-e',("tcp:${LocalPort}:interface=$privateAddress"),'-e','tcp:8001:interface=127.0.0.1','restaurant_system.asgi:application')
    if (!$Publish) {
        & $python @arguments
        exit $LASTEXITCODE
    }
    $server = Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $project -WindowStyle Hidden -PassThru
    if ($CloudflareQuick -and !$ManualKitchen) {
        $kitchenWorker = Start-Process -FilePath $python -ArgumentList @('manage.py','run_kitchen_demo') -WorkingDirectory $project -WindowStyle Hidden -PassThru
    }
        $healthPath = if ($CloudflareQuick) { 'healthz/?readiness=1' } else { 'healthz/?readiness=tunnel' }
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
        $gatewayRaw = curl.exe --noproxy '*' -s -f --max-time 5 -H "Host: $Hostname" -H 'X-Forwarded-Proto: https' "http://127.0.0.1:8001/$healthPath"
        if ($LASTEXITCODE -ne 0 -or !$gatewayRaw) { throw 'The protected QR gateway on port 8001 is unavailable.' }
        $gatewayHealth = $gatewayRaw | ConvertFrom-Json
        if (!$localHealth.instance -or $gatewayHealth.instance -ne $localHealth.instance) {
            throw 'Port 8001 is not serving the same Daphne instance as the local website.'
        }
        Write-Host 'PostgreSQL: ONLINE'
        Write-Host 'Django: ONLINE'
        Write-Host 'Public Gateway: ONLINE on 127.0.0.1:8001'
        if ($CloudflareQuick -and (!$localHealth.instance -or $localHealth.qr_auto_confirm -ne $true)) {
            throw 'QR Auto Confirm is not enabled in the running Django process.'
        }
        Write-Host "Local: http://127.0.0.1:$LocalPort/"
        Write-Host "Public QR: https://$Hostname/"
        if ($adoptedNgrok) {
            Write-Host 'Using the existing ngrok endpoint for this hostname and gateway.'
        } elseif ($CloudflareNamed) {
            $cloudflared = Get-Command cloudflared -CommandType Application -ErrorAction Stop
            $agent = Start-Process -FilePath $cloudflared.Source -ArgumentList @('tunnel','run') -WorkingDirectory $project -WindowStyle Hidden -RedirectStandardError $agentErrors -PassThru
        } elseif (!$CloudflareQuick) {
            try {
                if (!$ngrok) { throw 'ngrok executable not found.' }
                $agent = Start-Process -FilePath $ngrok.Source -ArgumentList @('http','http://127.0.0.1:8001',"--url=https://$Hostname",'--inspect=false') -WorkingDirectory $project -WindowStyle Hidden -RedirectStandardError $agentErrors -PassThru
            } catch {
                Write-Warning 'Ngrok could not start. Public QR is offline. LOCAL remains available.'
                $server.WaitForExit()
                throw 'Daphne stopped.'
            }
        }
        $origin = [uri]"https://$Hostname/"
        # Probe the upstream response. Browsers on ngrok Free accept Visit Site separately.
        $probe = if (!$useCloudflare) { @('-H','ngrok-skip-browser-warning: 1') } else { @() }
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
            if ($assetsReady) {
                $rawHealth = curl.exe -s -f --max-time 5 @probe ([uri]::new($origin, $healthPath).AbsoluteUri)
                $publicHealth = $null
                if ($LASTEXITCODE -eq 0 -and $rawHealth) {
                    try { $publicHealth = $rawHealth | ConvertFrom-Json } catch { $publicHealth = $null }
                }
                $assetsReady = $publicHealth.status -eq 'ok' -and $localHealth.instance -and
                    $publicHealth.instance -eq $localHealth.instance
                if ($CloudflareQuick) { $assetsReady = $assetsReady -and $publicHealth.qr_auto_confirm -eq $true }
                else { $assetsReady = $assetsReady -and $publicHealth.qr_origin -eq $origin.AbsoluteUri.TrimEnd('/') }
            }
            foreach ($check in $checks) {
                if (!$assetsReady) { break }
                $path = [regex]::Match($menu, $check.Pattern).Value
                if (!$path) { $assetsReady = $false; break }
                $response = curl.exe -s --max-time 5 @probe -o NUL -w '%{http_code} %{content_type}' ([uri]::new($origin, $path).AbsoluteUri)
                if ($LASTEXITCODE -ne 0 -or $response -notmatch $check.Mime) { $assetsReady = $false; break }
            }
            if ($assetsReady -and $CloudflareNamed) {
                foreach ($privatePath in @('management/', 'work/', 'admin/')) {
                    $status = curl.exe -s --max-time 5 -o NUL -w '%{http_code}' ([uri]::new($origin, $privatePath).AbsoluteUri)
                    if ($LASTEXITCODE -ne 0 -or $status -ne '404') { $assetsReady = $false; break }
                }
            }
            if (!$assetsReady -and (!$agent -or !$agent.HasExited)) { Start-Sleep -Seconds 2 }
        } while (!$assetsReady -and (!$agent -or !$agent.HasExited) -and (Get-Date) -lt $deadline)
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
                & $python manage.py export_quick_table_qr
                if ($LASTEXITCODE -ne 0) { throw 'QR image export failed. Do not use a previous QR archive.' }
            }
            Write-Host 'READY: public menu, CSS, JavaScript and a dish image returned the expected HTTP status and MIME types.'
        } elseif (!$agent -or !$agent.HasExited) {
            Write-Warning 'Public assets did not pass the HTTPS check. Django and the tunnel are still running for diagnosis.'
        }
        $nextProbe = (Get-Date).AddSeconds(15)
        $lastPublicOnline = $null
        while (!$agent -or !$agent.WaitForExit(500)) {
            if ((Get-Date) -ge $nextProbe) {
                if ($adoptedNgrok) {
                    $endpoints = @(Get-NgrokEndpoints)
                    if ($endpoints.Count -ne 1 -or !(Test-ExpectedNgrokEndpoint $endpoints[0])) {
                        Write-Warning 'The adopted ngrok endpoint stopped or changed. LOCAL remains available.'
                        $server.WaitForExit()
                        throw 'Daphne stopped.'
                    }
                }
                $current = curl.exe -s -f --max-time 5 @probe ([uri]::new($origin, $healthPath).AbsoluteUri)
                $state = $null
                if ($LASTEXITCODE -eq 0 -and $current) {
                    try { $state = $current | ConvertFrom-Json } catch { $state = $null }
                }
                $online = $state.status -eq 'ok' -and $state.instance -eq $localHealth.instance -and
                    ($CloudflareQuick -or $state.qr_origin -eq $origin.AbsoluteUri.TrimEnd('/'))
                if ($online -ne $lastPublicOnline) {
                    if ($online) { Write-Host "Public gateway ONLINE: $origin" }
                    else { Write-Warning "Public gateway OFFLINE or QR origin mismatch: $origin" }
                    $lastPublicOnline = $online
                }
                $nextProbe = (Get-Date).AddSeconds(15)
            }
            if ($server.HasExited) { throw 'Daphne stopped. The public endpoint will be closed.' }
            if ($kitchenWorker -and $kitchenWorker.HasExited) { throw 'Kitchen demo worker stopped.' }
            if (!$agent) {
                Start-Sleep -Milliseconds 500
                if ($CloudflareQuick -and (Get-QuickHostname) -ne $Hostname) {
                    throw 'The adopted Cloudflare Quick Tunnel stopped or changed hostname.'
                }
            }
        }
        if (!$useCloudflare) {
            $errorCodes = [regex]::Matches((Get-Content -LiteralPath $agentErrors -Raw -ErrorAction SilentlyContinue) + '', 'ERR_NGROK_\d+') |
                ForEach-Object Value | Select-Object -Unique
            Write-Warning "Ngrok stopped (exit $($agent.ExitCode) $($errorCodes -join ', ')). Public QR is offline. LOCAL remains available."
            $server.WaitForExit()
            throw 'Daphne stopped.'
        }
        if ($CloudflareNamed) {
            Write-Warning 'Cloudflare connector stopped. Public QR is offline. LOCAL remains available.'
            $server.WaitForExit()
            throw 'Daphne stopped.'
        }
        if ($agent.ExitCode -ne 0) {
            throw "Cloudflare agent exited with code $($agent.ExitCode)."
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
