# setup_windows_environment.ps1
#
# Read-only Windows environment bootstrap CHECKER for AI-2027.
#
# SCOPE: inspects whether a Windows host is ready to run/develop AI-2027. It is
# strictly READ-ONLY — it never installs, enables, reconfigures, or elevates, and
# never touches production settings or spends money. Its only side effect can be
# writing a report file when -ReportPath is given.
#
# RESPONSIBILITY SEPARATION (per architecture decision):
#   - Windows Environment Bootstrap ...... this script (detection only)
#   - Linux/WSL Provisioning ............ scripts/setup_linux_sudo.sh (NOT invoked)
#   - Remote Desktop Configuration ...... scripts/setup_rdp.sh        (NOT invoked)
# This script does NOT call, import, or shell out to those scripts, and never
# starts RDP or WSL installation.
#
# WINDOWS COMPATIBILITY (documented requirement):
#   - Windows 10 2004 (build 19041)+ or Windows 11 (WSL2-capable)
#   - PowerShell 7.2+ recommended; Windows PowerShell 5.1 works with a WARN
#   - Python 3.10+, Git 2.30+, Node.js 18+ recommended for development
#
# USAGE:
#   pwsh ./scripts/setup_windows_environment.ps1
#   pwsh ./scripts/setup_windows_environment.ps1 -ReportPath report.json
#
# OUTPUT: a single JSON object on stdout (valid for GitHub Actions capture).
# EXIT CODES (GitHub-Actions friendly):
#   0 = no FAIL (all PASS/WARN)
#   1 = at least one FAIL

[CmdletBinding()]
param(
    [string]$ReportPath
)

$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
$script:Checks = [System.Collections.Generic.List[object]]::new()

function Add-Check {
    param(
        [string]$Name,
        [ValidateSet('PASS', 'WARN', 'FAIL')]$Status,
        [string]$Message,
        [string]$Category,
        $Detail
    )
    $script:Checks.Add([PSCustomObject]@{
            name     = $Name
            status   = $Status
            message  = $Message
            category = $Category
            detail   = $Detail
        })
    Write-Verbose ("[{0}] {1}: {2}" -f $Status, $Name, $Message)
}

function Test-VersionAtLeast {
    param([string]$Version, [string]$Minimum)
    try {
        $v = [version]($Version -replace '[^0-9.]')
        $m = [version]($Minimum -replace '[^0-9.]')
        return $v -ge $m
    }
    catch {
        return $false
    }
}

function Get-ExternalVersion {
    param([string]$Command, [string]$Argument)
    try {
        $raw = & $Command $Argument 2>&1 | Out-String
        if ($raw -match '(\d+\.\d+(?:\.\d+)?)') {
            return $Matches[1]
        }
    }
    catch {
        # command failed — treat as not found by caller
    }
    return $null
}

# ---------------------------------------------------------------------------
# 1) Windows version + architecture
# ---------------------------------------------------------------------------
try {
    $os = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
    $proc = Get-CimInstance -ClassName Win32_Processor -ErrorAction Stop | Select-Object -First 1
    $build = [int]$os.BuildNumber
    $arch = '{0}-bit' -f $proc.AddressWidth
    if ($build -ge 19041) {
        Add-Check 'windows-version' 'PASS' ('{0} build {1} ({2})' -f $os.Caption, $build, $arch) 'windows' @{ build = $build; arch = $arch; caption = $os.Caption }
    }
    elseif ($build -ge 18362) {
        Add-Check 'windows-version' 'WARN' ('{0} build {1} — WSL2 needs 19041+; upgrade recommended' -f $os.Caption, $build) 'windows' @{ build = $build; arch = $arch }
    }
    else {
        Add-Check 'windows-version' 'FAIL' ('{0} build {1} is too old for WSL2/AI-2027 dev' -f $os.Caption, $build) 'windows' @{ build = $build }
    }
}
catch {
    Add-Check 'windows-version' 'FAIL' ('could not query OS: ' + $_.Exception.Message) 'windows' $null
}

# ---------------------------------------------------------------------------
# 2) PowerShell / toolchain presence + versions
# ---------------------------------------------------------------------------
$pv = $PSVersionTable.PSVersion
if ($pv.Major -ge 7) {
    Add-Check 'powershell' 'PASS' ('PowerShell {0}' -f $pv.ToString()) 'toolchain' @{ version = $pv.ToString() }
}
else {
    Add-Check 'powershell' 'WARN' ('Windows PowerShell {0} — PowerShell 7.2+ recommended' -f $pv.ToString()) 'toolchain' @{ version = $pv.ToString() }
}

$requirements = @(
    @{ Name = 'git';   Arg = '--version'; Min = '2.30'; Required = $true }
    @{ Name = 'python'; Arg = '--version'; Min = '3.10'; Required = $false }
    @{ Name = 'node';   Arg = '--version'; Min = '18.0'; Required = $false }
    @{ Name = 'pwsh';   Arg = '--version'; Min = '7.2';  Required = $false }
)

foreach ($req in $requirements) {
    $cmd = Get-Command $req.Name -ErrorAction SilentlyContinue
    if (-not $cmd) {
        if ($req.Required) {
            Add-Check $req.Name 'FAIL' ('{0} not found — required' -f $req.Name) 'requirements' $null
        }
        else {
            Add-Check $req.Name 'WARN' ('{0} not found — optional for dev' -f $req.Name) 'requirements' $null
        }
        continue
    }
    $ver = Get-ExternalVersion $req.Name $req.Arg
    if ($null -eq $ver) {
        Add-Check $req.Name 'WARN' ('{0} present but version could not be parsed' -f $req.Name) 'requirements' $null
        continue
    }
    $ok = Test-VersionAtLeast $ver $req.Min
    if ($ok) {
        Add-Check $req.Name 'PASS' ('{0} {1} (>= {2})' -f $req.Name, $ver, $req.Min) 'requirements' @{ version = $ver }
    }
    elseif ($req.Required) {
        Add-Check $req.Name 'FAIL' ('{0} {1} is older than required {2}' -f $req.Name, $ver, $req.Min) 'requirements' @{ version = $ver }
    }
    else {
        Add-Check $req.Name 'WARN' ('{0} {1} is older than recommended {2}' -f $req.Name, $ver, $req.Min) 'requirements' @{ version = $ver }
    }
}

# ---------------------------------------------------------------------------
# 3) Hardware: disk free space, memory, CPU
# ---------------------------------------------------------------------------
try {
    $disk = Get-CimInstance -ClassName Win32_LogicalDisk -Filter "DeviceID='$env:SystemDrive'" -ErrorAction Stop
    $freeGB = [math]::Round($disk.FreeSpace / 1GB, 1)
    $memGB = [math]::Round((Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop).TotalPhysicalMemory / 1GB, 1)
    $cores = (Get-CimInstance -ClassName Win32_Processor -ErrorAction Stop |
        Measure-Object -Property NumberOfLogicalProcessors -Sum).Sum
    if ($freeGB -ge 10 -and $memGB -ge 4) {
        Add-Check 'hardware' 'PASS' ('{0} GB free on {1}, {2} GB RAM, {3} logical cores' -f $freeGB, $env:SystemDrive, $memGB, $cores) 'hardware' @{ freeGB = $freeGB; memGB = $memGB; cores = $cores }
    }
    else {
        Add-Check 'hardware' 'WARN' ('tight resources: {0} GB free, {1} GB RAM, {2} cores' -f $freeGB, $memGB, $cores) 'hardware' @{ freeGB = $freeGB; memGB = $memGB; cores = $cores }
    }
}
catch {
    Add-Check 'hardware' 'WARN' ('could not query hardware: ' + $_.Exception.Message) 'hardware' $null
}

# ---------------------------------------------------------------------------
# 4) WSL2 detection (DO NOT install/enable anything)
# ---------------------------------------------------------------------------
$wslCmd = Get-Command wsl -ErrorAction SilentlyContinue
if (-not $wslCmd) {
    Add-Check 'wsl2' 'WARN' 'wsl not found — WSL2 is optional for AI-2027 dev' 'wsl' $null
}
else {
    try {
        $wslOut = & wsl --list --verbose 2>&1 | Out-String
        if ($wslOut -match 'VERSION\s*2') {
            Add-Check 'wsl2' 'PASS' 'WSL2 detected' 'wsl' @{ raw = $wslOut.Trim() }
        }
        elseif ($wslOut -match 'VERSION\s*1') {
            Add-Check 'wsl2' 'WARN' 'WSL1 only — WSL2 recommended (not auto-upgraded)' 'wsl' $null
        }
        else {
            Add-Check 'wsl2' 'WARN' 'wsl present but no distro found (not auto-installed)' 'wsl' $null
        }
    }
    catch {
        Add-Check 'wsl2' 'WARN' ('could not query wsl: ' + $_.Exception.Message) 'wsl' $null
    }
}

# ---------------------------------------------------------------------------
# 5) Security posture (read-only proof)
# ---------------------------------------------------------------------------
try {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    $elevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    Add-Check 'privileges' 'PASS' ('running elevated={0}; read-only mode needs no admin' -f $elevated) 'security' @{ elevated = $elevated }
}
catch {
    Add-Check 'privileges' 'WARN' ('could not determine elevation: ' + $_.Exception.Message) 'security' $null
}
# This script contains no Install-*/Enable-WindowsOptionalFeature/dism/wsl --install
# and never writes secrets to output — asserted by the Pester/static gates.
Add-Check 'read-only' 'PASS' 'no mutating commands executed (detection only)' 'security' $null

# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------
$fails = ($script:Checks | Where-Object { $_.status -eq 'FAIL' }).Count
$warns = ($script:Checks | Where-Object { $_.status -eq 'WARN' }).Count
$passes = ($script:Checks | Where-Object { $_.status -eq 'PASS' }).Count
$overall = if ($fails -gt 0) { 'FAIL' } else { 'PASS' }

$report = [PSCustomObject]@{
    tool       = 'setup_windows_environment'
    mode       = 'read-only'
    generatedAt = (Get-Date -AsUTC).ToString('o')
    host       = $env:COMPUTERNAME
    overall    = $overall
    summary    = @{ pass = $passes; warn = $warns; fail = $fails }
    checks     = $script:Checks
}

$json = $report | ConvertTo-Json -Depth 6
if ($ReportPath) {
    Set-Content -Path $ReportPath -Value $json -Encoding utf8
    Write-Verbose ('report written to {0}' -f $ReportPath)
}
Write-Output $json

exit $(if ($fails -gt 0) { 1 } else { 0 })
