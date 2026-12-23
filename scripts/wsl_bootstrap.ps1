# ONNX2OM Studio - elevated bootstrap: enable WSL2 Windows features and install/update WSL.
# Must run as Administrator (launched through UAC by ONNX2OM Studio).
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File wsl_bootstrap.ps1 -ConfigPath <bootstrap_config.json>
# Output: <data_dir>\bootstrap\bootstrap.log and <data_dir>\bootstrap\bootstrap_result.json
param(
    [string]$ConfigPath = ""
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
$env:WSL_UTF8 = '1'

$dataDir = Split-Path -Parent $PSScriptRoot
if ($ConfigPath -and (Test-Path -LiteralPath $ConfigPath)) {
    try {
        $j = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($j.data_dir) { $dataDir = [string]$j.data_dir }
    } catch { }
}
$bdir = Join-Path $dataDir 'bootstrap'
try { if (-not (Test-Path -LiteralPath $bdir)) { New-Item -ItemType Directory -Force -Path $bdir | Out-Null } } catch { }
$logFile = Join-Path $bdir 'bootstrap.log'
$resFile = Join-Path $bdir 'bootstrap_result.json'

$script:errors = New-Object System.Collections.ArrayList
$script:actions = New-Object System.Collections.ArrayList
$script:featureChanged = $false
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Log {
    param([string]$msg)
    $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $msg
    try { [System.IO.File]::AppendAllText($logFile, $line + "`r`n", $utf8NoBom) } catch { }
}

function Log-Text {
    param([string]$prefix, [string]$text)
    if (-not $text) { return }
    foreach ($l in ($text -split "`r?`n")) {
        $s = $l.TrimEnd()
        if ($s.Trim()) { Log ($prefix + $s) }
    }
}

function Add-Err {
    param([string]$msg)
    [void]$script:errors.Add($msg)
    Log ("ERROR: " + $msg)
}

function Write-Result {
    param([bool]$ok, [bool]$reboot)
    $res = @{
        ok              = $ok
        reboot_required = $reboot
        errors          = @($script:errors)
        actions         = @($script:actions)
        time            = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
    }
    try {
        $json = $res | ConvertTo-Json -Depth 5
        [System.IO.File]::WriteAllText($resFile, $json, $utf8NoBom)
    } catch {
        Log ("failed to write result: " + $_.Exception.Message)
    }
}

function Invoke-Native {
    param([string]$FilePath, [string[]]$Arguments, [int]$TimeoutSec = 600)
    $outFile = Join-Path $bdir ("out_" + [guid]::NewGuid().ToString('N') + ".txt")
    $errFile = $outFile + ".err"
    $argLine = ($Arguments | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' '
    $res = @{ code = -1; out = "" }
    try {
        $p = Start-Process -FilePath $FilePath -ArgumentList $argLine -NoNewWindow -PassThru -RedirectStandardOutput $outFile -RedirectStandardError $errFile
    } catch {
        $res.out = "start failed: " + $_.Exception.Message
        return $res
    }
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while (-not $p.HasExited -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 300 }
    if (-not $p.HasExited) {
        try { $p.Kill() } catch { }
        $res.code = 124
        $res.out = "timeout after $TimeoutSec s"
    } else {
        $res.code = $p.ExitCode
    }
    $stdout = ""
    $stderr = ""
    try { if (Test-Path -LiteralPath $outFile) { $stdout = [System.IO.File]::ReadAllText($outFile, [System.Text.Encoding]::UTF8) } } catch { }
    try { if (Test-Path -LiteralPath $errFile) { $stderr = [System.IO.File]::ReadAllText($errFile, [System.Text.Encoding]::UTF8) } } catch { }
    try { Remove-Item -LiteralPath $outFile, $errFile -Force -ErrorAction SilentlyContinue } catch { }
    $res.out = (($stdout + "`n" + $stderr).Trim())
    return $res
}

Log "=========== ONNX2OM WSL bootstrap ==========="
Log ("data_dir = " + $dataDir)

# ---------------------------------------------------------------- admin check
$isAdmin = $false
try {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $pr = New-Object Security.Principal.WindowsPrincipal($id)
    $isAdmin = $pr.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
} catch { }
if (-not $isAdmin) {
    Add-Err "not elevated: administrator rights are required"
    Write-Result $false $false
    exit 0
}
Log "elevated: yes"

try {
    $cim = Get-CimInstance Win32_ComputerSystem -ErrorAction Stop
    $cpu = Get-CimInstance Win32_Processor -ErrorAction SilentlyContinue | Select-Object -First 1
    Log ("computer: {0} | HypervisorPresent={1} | VirtualizationFirmwareEnabled={2}" -f $cim.Model, $cim.HypervisorPresent, $cpu.VirtualizationFirmwareEnabled)
} catch { }

# ---------------------------------------------------------------- enable features
function Enable-Feature2 {
    param([string]$name)
    try {
        $f = Get-WindowsOptionalFeature -Online -FeatureName $name -ErrorAction Stop
        if ($f.State -eq 'Enabled') {
            Log ("feature " + $name + ": already Enabled")
            return $true
        }
        Log ("feature " + $name + ": state=" + $f.State + ", enabling ...")
        $r = Enable-WindowsOptionalFeature -Online -FeatureName $name -All -NoRestart -ErrorAction Stop
        $script:featureChanged = $true
        [void]$script:actions.Add("Enable " + $name)
        Log ("feature " + $name + ": enabled (RestartNeeded=" + $r.RestartNeeded + ")")
        if ($r.RestartNeeded) { $script:restartFromDism = $true }
        return $true
    } catch {
        Add-Err ("enable feature " + $name + " failed: " + $_.Exception.Message)
        return $false
    }
}

$script:restartFromDism = $false
$f1 = Enable-Feature2 "Microsoft-Windows-Subsystem-Linux"
$f2 = Enable-Feature2 "VirtualMachinePlatform"
if (-not ($f1 -and $f2)) {
    Write-Result $false $false
    exit 0
}

$wsl = Join-Path $env:SystemRoot "System32\wsl.exe"
if (-not (Test-Path -LiteralPath $wsl)) { $wsl = "wsl.exe" }
Log ("wsl binary: " + $wsl)

function Test-WslVersion {
    $r = Invoke-Native $wsl @("--version") 45
    Log ("wsl --version => exit " + $r.code)
    Log-Text "  | " $r.out
    $ok = ($r.code -eq 0) -and ($r.out -match '(?i)WSL|Kernel|内核')
    return @{ ok = $ok; out = $r.out; code = $r.code }
}

if ($script:featureChanged) {
    Log "Windows features were just enabled; a reboot is normally required before WSL2 can run."
    $v = Test-WslVersion
    if ($v.ok) {
        Log "WSL already responds without reboot."
        Write-Result $true $false
        exit 0
    }
    Write-Result $false $true
    exit 0
}

# ---------------------------------------------------------------- ensure WSL works
$v = Test-WslVersion
if (-not $v.ok) {
    Log "running: wsl --update --web-download"
    $u = Invoke-Native $wsl @("--update", "--web-download") 900
    Log ("wsl --update --web-download => exit " + $u.code)
    Log-Text "  | " $u.out
    if ($u.code -eq 0) { [void]$script:actions.Add("wsl --update --web-download") }
    if ($u.code -ne 0) {
        Log "running: wsl --update"
        $u2 = Invoke-Native $wsl @("--update") 900
        Log ("wsl --update => exit " + $u2.code)
        Log-Text "  | " $u2.out
        if ($u2.code -eq 0) { [void]$script:actions.Add("wsl --update") }
        else { $u = $u2 }
    }
    $v = Test-WslVersion
}

if (-not $v.ok) {
    Log "running: wsl --install --no-distribution"
    $i = Invoke-Native $wsl @("--install", "--no-distribution") 900
    Log ("wsl --install --no-distribution => exit " + $i.code)
    Log-Text "  | " $i.out
    if ($i.code -eq 0) { [void]$script:actions.Add("wsl --install --no-distribution") }
    $v = Test-WslVersion
}

if (-not $v.ok) {
    $st = Invoke-Native $wsl @("--status") 45
    Log ("wsl --status => exit " + $st.code)
    Log-Text "  | " $st.out
    $all = ($v.out + "`n" + $st.out)
    if ($all -match '(?i)restart|reboot|重启') {
        Log "wsl output indicates a restart is required."
        Write-Result $false $true
        exit 0
    }
    Add-Err "WSL is still not usable after update/install"
    $lastLine = ($all -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -Last 1)
    if ($lastLine) { Add-Err ("wsl says: " + $lastLine.Trim()) }
    Write-Result $false $false
    exit 0
}

Log "WSL is ready."
Write-Result $true $false
exit 0
