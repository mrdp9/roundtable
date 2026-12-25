# Install the `roundtable` CLI on Windows. No admin needed.
#
#   irm https://raw.githubusercontent.com/mrdp9/roundtable/main/install.ps1 | iex
#
# Run it again to upgrade. Pin a release: $env:ROUNDTABLE_REF="v0.3.0" (default: main).
# From a checkout, .\install.ps1 installs that checkout.
& {
    $ErrorActionPreference = 'Stop'
    $Repo = if ($env:ROUNDTABLE_REPO) { $env:ROUNDTABLE_REPO } else { 'mrdp9/roundtable' }
    $Ref = if ($env:ROUNDTABLE_REF) { $env:ROUNDTABLE_REF } else { 'main' }
    $Prefix = Join-Path $env:LOCALAPPDATA 'Programs\roundtable'
    $Bin = Join-Path $env:USERPROFILE '.local\bin'

    if ($PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot 'pyproject.toml'))) { $Src = $PSScriptRoot }
    elseif ($env:ROUNDTABLE_SRC) { $Src = $env:ROUNDTABLE_SRC }
    else { $Src = "https://github.com/$Repo/archive/$Ref.zip" }

    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        Write-Host 'x git is required: winget install Git.Git' -ForegroundColor Red; return
    }
    # Find Python 3.10+ (skip the Microsoft Store stub, which fails the version check).
    $py = $null
    foreach ($c in @(@('py', '-3'), @('python'), @('python3'))) {
        if (-not (Get-Command $c[0] -ErrorAction SilentlyContinue)) { continue }
        $exe = $c[0]; $extra = @($c | Select-Object -Skip 1)
        $ErrorActionPreference = 'Continue'
        & $exe @extra -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>&1 | Out-Null
        $good = ($LASTEXITCODE -eq 0)
        $ErrorActionPreference = 'Stop'
        if ($good) { $py = $c; break }
    }
    if (-not $py) { Write-Host 'x Python 3.10+ is required: winget install Python.Python.3.12' -ForegroundColor Red; return }

    $venvPy = Join-Path $Prefix 'venv\Scripts\python.exe'
    if (-not (Test-Path $venvPy)) {
        Write-Host "> creating $Prefix" -ForegroundColor Cyan
        New-Item -ItemType Directory -Force $Prefix | Out-Null
        $exe = $py[0]; $extra = @($py | Select-Object -Skip 1)
        & $exe @extra -m venv (Join-Path $Prefix 'venv')
        if ($LASTEXITCODE -ne 0) { Write-Host 'x could not create a Python venv' -ForegroundColor Red; return }
    }
    Write-Host "> installing roundtable from $Src" -ForegroundColor Cyan
    & $venvPy -m pip install -q --disable-pip-version-check --upgrade --force-reinstall $Src
    if ($LASTEXITCODE -ne 0) { Write-Host 'x pip install failed' -ForegroundColor Red; return }

    New-Item -ItemType Directory -Force $Bin | Out-Null
    Set-Content -Path (Join-Path $Bin 'roundtable.cmd') -Encoding ASCII `
        -Value "@`"$venvPy`" -m roundtable %*"
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if (-not $userPath) { $userPath = '' }
    if (($userPath -split ';') -notcontains $Bin) {
        [Environment]::SetEnvironmentVariable('Path', ($userPath.TrimEnd(';') + ";$Bin").TrimStart(';'), 'User')
    }
    if (($env:Path -split ';') -notcontains $Bin) { $env:Path = "$env:Path;$Bin" }

    $ver = & $venvPy -m roundtable --version
    Write-Host "v $ver installed" -ForegroundColor Green
    Write-Host ''
    Write-Host '  Start a team hub:   roundtable hub init'
    Write-Host '  Join a team:        roundtable join <invite code>'
    Write-Host '  Check this machine: roundtable doctor'
    Write-Host '  Upgraded? Restart:  roundtable restart'
}
