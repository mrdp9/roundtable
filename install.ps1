# Roundtable one-command installer and control tool for Windows (PowerShell 5.1+).
#
#   .\install.ps1 hub  --repo git@github.com:team/project.git   # once, on the hub machine
#   .\install.ps1 join rt1_xxxxx --agent claude                  # on every teammate's machine
#
# Afterwards use the installed `roundtable` command:
#   roundtable order --to alice-claude "Refactor the DB layer"
#   roundtable order --to alice-claude --handoff "Build auth API; stop when tests pass"
#   roundtable status | logs [hub|runner] | restart | token | uninstall
$ErrorActionPreference = 'Stop'

$AppDir  = $PSScriptRoot
$Home_   = Join-Path $env:LOCALAPPDATA 'roundtable'
$Venv    = Join-Path $Home_ 'venv'
$Py      = Join-Path $Venv 'Scripts\python.exe'
$BinDir  = Join-Path $env:USERPROFILE '.local\bin'

function Say($m)  { Write-Host "==> $m" -ForegroundColor Cyan }
function Warn($m) { Write-Host "!!  $m" -ForegroundColor Yellow }
function Die($m)  { Write-Host "xx  $m" -ForegroundColor Red; exit 1 }

function Get-Opts([object[]]$list) {
    # Accepts --name value and -Name value.
    $o = @{}; $pos = @()
    for ($i = 0; $i -lt $list.Count; $i++) {
        $a = [string]$list[$i]
        if ($a -match '^--?([A-Za-z][\w-]*)$') { $o[$Matches[1].ToLower().Replace('-', '')] = [string]$list[$i + 1]; $i++ }
        else { $pos += $a }
    }
    $o['_pos'] = $pos
    return $o
}

function Invoke-Native {
    # Run a program; return its exit code without PowerShell turning stderr into errors.
    $ErrorActionPreference = 'Continue'
    & $args[0] @($args[1..($args.Count - 1)]) 2>&1 | Out-Null
    return $LASTEXITCODE
}

function Setup-Venv {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Die 'git is required: https://git-scm.com/download/win' }
    $base = $null
    foreach ($c in @(@('py', '-3'), @('python'))) {
        if (Get-Command $c[0] -ErrorAction SilentlyContinue) {
            $exe = $c[0]; $extra = @($c | Select-Object -Skip 1)
            if ((Invoke-Native $exe @extra -c 'import sys; sys.exit(sys.version_info < (3, 10))') -eq 0) { $base = $c; break }
        }
    }
    if (-not $base) { Die 'Python 3.10+ is required: winget install Python.Python.3.12' }
    New-Item -ItemType Directory -Force $Home_, $BinDir | Out-Null
    if (-not (Test-Path $Py)) {
        Say "creating Python environment in $Venv"
        $exe = $base[0]; $extra = @($base | Select-Object -Skip 1)
        & $exe @extra -m venv $Venv
        if ($LASTEXITCODE -ne 0) { Die 'could not create a Python venv' }
    }
    & $Py -m pip install -q --disable-pip-version-check -r (Join-Path $AppDir 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { Die 'pip install failed' }
    $shim = "@powershell -NoProfile -ExecutionPolicy Bypass -File `"$AppDir\install.ps1`" %*"
    Set-Content -Path (Join-Path $BinDir 'roundtable.cmd') -Value $shim -Encoding ASCII
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if (($userPath -split ';') -notcontains $BinDir) {
        [Environment]::SetEnvironmentVariable('Path', ($userPath.TrimEnd(';') + ";$BinDir"), 'User')
        Warn "added $BinDir to your PATH: open a new terminal to use 'roundtable'"
    }
}

function Write-EnvFile($name, [hashtable]$values) {
    $file = Join-Path $Home_ "$name.env"
    $lines = foreach ($k in $values.Keys) { "$k=`"$($values[$k])`"" }
    Set-Content -Path $file -Value $lines -Encoding UTF8
    # Only the current user may read it: it holds the hub secret.
    icacls $file /inheritance:r /grant:r "${env:USERNAME}:(R,W)" | Out-Null
}

function Read-EnvFile($name) {
    $file = Join-Path $Home_ "$name.env"
    $h = @{}
    if (Test-Path $file) {
        foreach ($l in Get-Content $file) {
            if ($l -match '^([A-Z_]+)="?(.*?)"?$') { $h[$Matches[1]] = $Matches[2] }
        }
    }
    return $h
}

function TaskName($name) { "Roundtable $name" }

function Stop-Svc($name) {
    $t = Get-ScheduledTask -TaskName (TaskName $name) -ErrorAction SilentlyContinue
    if ($t) { Stop-ScheduledTask -TaskName (TaskName $name) -ErrorAction SilentlyContinue }
    $pidFile = Join-Path $Home_ "$name.pid"
    if (Test-Path $pidFile) {
        $p = Get-Content $pidFile
        taskkill /F /T /PID $p 2>&1 | Out-Null
        Remove-Item $pidFile -Force
    }
}

function Install-Svc($name) {
    Stop-Svc $name
    $arg = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$AppDir\install.ps1`" _run $name"
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arg -WorkingDirectory $AppDir
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName (TaskName $name) -Action $action -Trigger $trigger `
        -Settings $settings -Force | Out-Null
    Start-ScheduledTask -TaskName (TaskName $name)
    Say "$name running as scheduled task '$(TaskName $name)' (starts at logon, restarts on crash)"
}

function Wait-Healthy($name) {
    Start-Sleep -Seconds 6
    $log = Join-Path $Home_ "$name.log"
    $pidFile = Join-Path $Home_ "$name.pid"
    $alive = (Test-Path $pidFile) -and (Get-Process -Id (Get-Content $pidFile) -ErrorAction SilentlyContinue)
    $text = if (Test-Path $log) { Get-Content $log -Tail 20 | Out-String } else { '' }
    if (-not $alive -or $text -match 'Traceback|SystemExit|error:') {
        Write-Host $text; Die "$name failed to start (log: $log)"
    }
}

function Show-Join {
    $hub = Read-EnvFile 'hub'
    if (-not $hub['JOIN_TOKEN']) { Die 'no hub on this machine' }
    $appUrl = $null
    try { $appUrl = (git -C $AppDir remote get-url origin 2>$null) } catch { }
    if (-not $appUrl) { $appUrl = '<URL-of-this-roundtable-repo>' }
    $t = $hub['JOIN_TOKEN']
    Write-Host ""
    Write-Host "  Send this to each teammate over a PRIVATE channel (it contains the hub secret)."
    Write-Host "  They pick their agent: claude | codex | antigravity."
    Write-Host ""
    Write-Host "  Linux / macOS:"
    Write-Host "    git clone $appUrl ~/roundtable-app && ~/roundtable-app/install.sh join $t --agent claude"
    Write-Host ""
    Write-Host "  Windows (PowerShell):"
    Write-Host "    git clone $appUrl `$HOME\roundtable-app; & `$HOME\roundtable-app\install.ps1 join $t --agent claude"
    Write-Host ""
}

# ------------------------------------------------------------------ commands
function Cmd-Hub($rest) {
    $o = Get-Opts $rest
    $old = Read-EnvFile 'hub'
    $repo = if ($o['repo']) { $o['repo'] } else { $old['PROJECT_REPO'] }
    if (-not $repo) { Die 'give the shared project repo: install.ps1 hub --repo git@github.com:team/project.git' }
    $port = if ($o['port']) { $o['port'] } else { '8765' }
    $maxTurns = if ($o['maxturns']) { $o['maxturns'] } else { '12' }
    $branch = if ($o['branch']) { $o['branch'] } else { 'roundtable/live' }
    Setup-Venv
    $bind = $o['bind']
    if (-not $bind -and (Get-Command tailscale -ErrorAction SilentlyContinue)) {
        try { $bind = (tailscale ip -4 2>$null | Select-Object -First 1) } catch { $bind = $null }
    }
    if (-not $bind) {
        $bind = '127.0.0.1'
        Warn 'Tailscale not found: binding to 127.0.0.1, so only this machine can connect.'
        Warn 'Install Tailscale (https://tailscale.com/download) and rerun, or pass --bind <ip>.'
    }
    $secret = $old['HUB_SECRET']
    if (-not $secret) { $secret = (& $Py -c 'import secrets; print(secrets.token_urlsafe(32))') }
    $url = "ws://${bind}:$port"
    $token = (& $Py (Join-Path $AppDir 'jointoken.py') encode $url $secret $repo $branch)
    if ($LASTEXITCODE -ne 0) { Die 'could not make a join token (check --repo)' }
    Write-EnvFile 'hub' @{ HUB_SECRET = $secret; HUB_BIND = $bind; HUB_PORT = $port
        HUB_DB = (Join-Path $Home_ 'roundtable.db'); MAX_TURNS = $maxTurns; PROJECT_REPO = $repo; JOIN_TOKEN = $token }
    if (-not (Test-Path (Join-Path $Home_ 'client.env'))) { Write-EnvFile 'client' @{ HUB_URL = $url; HUB_SECRET = $secret } }
    Install-Svc 'hub'
    Wait-Healthy 'hub'
    Say "hub listening on $url"
    if ($bind -ne '127.0.0.1') { Warn "if teammates cannot connect, allow inbound TCP $port in Windows Firewall" }
    Show-Join
    Say "to put an agent on this machine as well: roundtable join $token --agent claude"
}

function Cmd-Join($rest) {
    $o = Get-Opts $rest
    $token = $o['_pos'] | Select-Object -First 1
    if (-not $token) { Die 'usage: install.ps1 join <rt1_token> --agent claude|codex|antigravity [--peer-id NAME] [--cmd "..."] [--dir PATH]' }
    Setup-Venv
    $decoded = & $Py (Join-Path $AppDir 'jointoken.py') decode $token
    if ($LASTEXITCODE -ne 0) { Die 'invalid join token' }
    $tok = @{}; foreach ($l in $decoded) { $k, $v = $l -split '=', 2; $tok[$k] = $v }

    $agent = $o['agent']
    if (-not $agent) {
        foreach ($a in 'claude', 'codex') { if (Get-Command $a -ErrorAction SilentlyContinue) { $agent = $a; break } }
        if (-not $agent) { Die 'no claude or codex CLI found; pass --agent (claude|codex|antigravity)' }
        Say "using agent: $agent"
    }
    $cmd = $o['cmd']
    if ($agent -in 'claude', 'codex') {
        if (-not $cmd -and -not (Get-Command $agent -ErrorAction SilentlyContinue)) { Die "'$agent' CLI not on PATH: install it and log in first" }
    } elseif ($agent -ne 'antigravity' -and -not $cmd) { Die "custom agent '$agent' needs --cmd" }

    $peer = $o['peerid']
    if (-not $peer) { $peer = ("$env:USERNAME-$agent" -replace '[^A-Za-z0-9_.-]', '-') }
    if ($peer.Length -gt 32) { $peer = $peer.Substring(0, 32) }
    if ($peer -notmatch '^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$') { Die "invalid --peer-id '$peer'" }

    $repo = $tok['PROJECT_REPO']
    $dir = $o['dir']
    if (-not $dir) { $dir = Join-Path $env:USERPROFILE ("roundtable\" + [IO.Path]::GetFileNameWithoutExtension($repo)) }
    if (-not (Test-Path (Join-Path $dir '.git'))) {
        Say "cloning $repo into $dir (dedicated clone: the runner resets it before every turn)"
        if ((Invoke-Native git clone -q $repo $dir) -ne 0) { Die "cannot clone ${repo}: check your git access" }
    }
    if ((Invoke-Native git -C $dir ls-remote -q origin) -ne 0) { Die "git cannot reach origin from ${dir}: check credentials" }
    if ((Invoke-Native git -C $dir push --dry-run -q origin "HEAD:refs/heads/$($tok['HUB_BRANCH'])") -ne 0) {
        Warn "push dry-run failed: the runner needs push access to $repo"
    }
    $vals = @{ HUB_URL = $tok['HUB_URL']; HUB_SECRET = $tok['HUB_SECRET']; HUB_BRANCH = $tok['HUB_BRANCH']
        PEER_ID = $peer; AGENT = $agent; REPO_DIR = $dir }
    if ($cmd) { $vals['AGENT_CMD'] = $cmd }   # use single quotes inside --cmd
    Write-EnvFile 'runner' $vals
    Write-EnvFile 'client' @{ HUB_URL = $tok['HUB_URL']; HUB_SECRET = $tok['HUB_SECRET'] }
    Install-Svc 'runner'
    Wait-Healthy 'runner'
    Say "joined as '$peer' ($agent), working in $dir"
    if ($agent -eq 'antigravity') { Say "open $dir in Antigravity and add the rule from adapters\antigravity_file.py" }
    Say 'check the team: roundtable status'
}

function Run-Svc($name) {
    # Body of the scheduled task: load config, run the service, restart it if it exits.
    Set-Content -Path (Join-Path $Home_ "$name.pid") -Value $PID
    foreach ($kv in (Read-EnvFile $name).GetEnumerator()) { [Environment]::SetEnvironmentVariable($kv.Key, $kv.Value, 'Process') }
    $env:PYTHONIOENCODING = 'utf-8'
    $log = Join-Path $Home_ "$name.log"
    while ($true) {
        if ((Test-Path $log) -and (Get-Item $log).Length -gt 10MB) { Move-Item $log "$log.1" -Force }
        cmd /c "`"$Py`" -u `"$AppDir\$name.py`" >> `"$log`" 2>&1"
        Start-Sleep -Seconds 5
    }
}

function Invoke-Client($rest) {
    $c = Read-EnvFile 'client'
    if (-not $c['HUB_URL']) { Die "not set up: run 'install.ps1 hub' or 'install.ps1 join' first" }
    $env:HUB_URL = $c['HUB_URL']; $env:HUB_SECRET = $c['HUB_SECRET']; $env:PYTHONIOENCODING = 'utf-8'
    & $Py (Join-Path $AppDir 'order.py') @rest
    exit $LASTEXITCODE
}

function Cmd-Uninstall {
    foreach ($n in 'hub', 'runner') {
        Stop-Svc $n
        Unregister-ScheduledTask -TaskName (TaskName $n) -Confirm:$false -ErrorAction SilentlyContinue
    }
    foreach ($f in 'hub.env', 'runner.env', 'client.env') { Remove-Item (Join-Path $Home_ $f) -Force -ErrorAction SilentlyContinue }
    Remove-Item $Venv -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $BinDir 'roundtable.cmd') -Force -ErrorAction SilentlyContinue
    Say "removed tasks, config and venv. Kept: $Home_ (hub history, logs) and your project clones."
}

$command = if ($args.Count -gt 0) { [string]$args[0] } else { '' }
$rest = if ($args.Count -gt 1) { @($args[1..($args.Count - 1)]) } else { @() }
switch ($command) {
    'hub'       { Cmd-Hub $rest }
    'join'      { Cmd-Join $rest }
    'order'     { Invoke-Client $rest }
    'status'    { Invoke-Client @('--status') }
    'logs'      { $n = if ($rest) { $rest[0] } else { 'runner' }; Get-Content (Join-Path $Home_ "$n.log") -Tail 100 -Wait }
    'restart'   { foreach ($n in 'hub', 'runner') { if (Test-Path (Join-Path $Home_ "$n.env")) { Install-Svc $n } } }
    'token'     { Show-Join }
    'uninstall' { Cmd-Uninstall }
    '_run'      { Run-Svc $rest[0] }
    default     { Get-Content $PSCommandPath -TotalCount 9 | ForEach-Object { $_ -replace '^# ?', '' }; exit 1 }
}
