<#
.SYNOPSIS
    Read-only Windows environment bootstrap checker for AI-2027.

.DESCRIPTION
    Inspects whether a Windows machine satisfies the operating system, hardware,
    toolchain, and security prerequisites to run and develop AI-2027 without
    modifying host or production settings.

    Architectural separation (three distinct responsibilities):
      1. Windows Environment Bootstrap : this script (read-only inspection only)
      2. Linux / WSL Provisioning      : separate Linux layer (never invoked here)
      3. Remote Desktop Configuration  : separate RDP layer   (never invoked here)

    WSL2 and RDP are outside automatic execution scope:
      - WSL2 and installed Linux distributions are passively inspected only.
      - Windows features, packages, services, and execution policies are never
        installed, enabled, or modified.

    Documented Windows compatibility:
      - Windows 10 version 2004 (Build 19041)+, Windows 11 (Build 22000+), or
        Windows Server 2022/2025 (Build 20348+) on 64-bit (AMD64 / ARM64) -> PASS.
      - Windows 10 builds 18362..19040 -> WARN (WSL2 requires Build 19041+).
      - Older Windows builds (< 18362), 32-bit OS, or non-Windows -> FAIL.
      - PowerShell 7.2+ (Core) recommended -> PASS; Windows PowerShell 5.1
        (Desktop) is compatible and runs cleanly -> WARN.
      - Toolchain floors: Git >= 2.30 (required), Python >= 3.11 for python-2027
        (required; 3.10.x gives WARN for stdlib-only kernel), Node.js >= 20.0
        recommended (>= 18.0 compatible, optional), uv / docker / ollama optional.

    Security & zero-cost guarantees:
      - Default and sole mode: read-only.
      - Never requests or uses Administrator elevation.
      - Never reads, hashes, or prints secret environment variables.
      - Zero network calls and zero paid cloud operations (MAX_SPEND_USD = 0).

.PARAMETER ReportPath
    Optional file path where the UTF-8 (no BOM) JSON report will also be saved.
    When omitted, zero files are written to disk.

.PARAMETER FailOnWarn
    Optional switch for strict CI gates: exits with code 1 when overall status
    is WARN as well as FAIL. Default exits 0 on PASS/WARN and 1 on FAIL.

.PARAMETER NoExecute
    Loads helper functions only without running checks or exiting (used by Pester
    unit tests via dot-sourcing).

.EXAMPLE
    pwsh -NoProfile -File ./scripts/setup_windows_environment.ps1

.EXAMPLE
    pwsh -NoProfile -File ./scripts/setup_windows_environment.ps1 -ReportPath ./windows-env-report.json
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $false)]
    [string]$ReportPath,

    [Parameter(Mandatory = $false)]
    [switch]$FailOnWarn,

    [Parameter(Mandatory = $false)]
    [switch]$NoExecute
)

$ErrorActionPreference = 'Stop'

function ConvertTo-CheckRecord {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Name,

        [Parameter(Mandatory = $true)]
        [ValidateSet('PASS', 'WARN', 'FAIL')]
        [string]$Status,

        [Parameter(Mandatory = $true)]
        [string]$Category,

        [Parameter(Mandatory = $true)]
        [string]$Message,

        [Parameter(Mandatory = $false)]
        $Detail = $null
    )

    Write-Verbose ('[{0}] ({1}) {2}: {3}' -f $Status, $Category, $Name, $Message)
    return [PSCustomObject]@{
        name     = $Name
        status   = $Status
        category = $Category
        message  = $Message
        detail   = $Detail
    }
}

function ConvertFrom-VersionText {
    param(
        [Parameter(Mandatory = $false)]
        [AllowEmptyString()]
        [string]$RawText
    )

    if ([string]::IsNullOrWhiteSpace($RawText)) {
        return $null
    }
    if ($RawText -match '(\d+\.\d+(?:\.\d+)?)') {
        return $Matches[1]
    }
    return $null
}

function Test-VersionFloor {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Version,

        [Parameter(Mandatory = $true)]
        [string]$Minimum
    )

    try {
        $parsedVersion = ConvertFrom-VersionText -RawText $Version
        $parsedMinimum = ConvertFrom-VersionText -RawText $Minimum
        if ($null -eq $parsedVersion -or $null -eq $parsedMinimum) {
            return $false
        }
        return ([version]$parsedVersion -ge [version]$parsedMinimum)
    }
    catch {
        Write-Verbose ('Version comparison failed ({0} vs {1}): {2}' -f $Version, $Minimum, $_.Exception.Message)
        return $false
    }
}

function Test-WindowsStoreStubPath {
    param(
        [Parameter(Mandatory = $false)]
        [AllowEmptyString()]
        [string]$ExecutablePath
    )

    if ([string]::IsNullOrWhiteSpace($ExecutablePath)) {
        return $false
    }
    return ($ExecutablePath -like '*\Microsoft\WindowsApps\*')
}

function Get-ToolVersion {
    param(
        [Parameter(Mandatory = $true)]
        [string]$ExecutablePath,

        [Parameter(Mandatory = $true)]
        [string[]]$Arguments
    )

    if (Test-WindowsStoreStubPath -ExecutablePath $ExecutablePath) {
        return $null
    }

    $previousEap = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $rawOutput = & $ExecutablePath @Arguments 2>&1 | Out-String
        return (ConvertFrom-VersionText -RawText $rawOutput)
    }
    catch {
        Write-Verbose ('Tool probe failed for {0}: {1}' -f $ExecutablePath, $_.Exception.Message)
        return $null
    }
    finally {
        $ErrorActionPreference = $previousEap
    }
}

function Get-PythonInstallation {
    param()

    $discovered = [System.Collections.Generic.List[string]]::new()

    $pyLauncher = Get-Command -Name 'py' -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -ne $pyLauncher -and -not (Test-WindowsStoreStubPath -ExecutablePath $pyLauncher.Source)) {
        $previousEap = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $pyListRaw = & $pyLauncher.Source -0 2>&1 | Out-String
            foreach ($line in ($pyListRaw -split '\r?\n')) {
                if ($line -match '^\s*-(?:V:)?(\d+\.\d+)') {
                    $verTag = $Matches[1]
                    if (-not $discovered.Contains($verTag)) {
                        $discovered.Add($verTag)
                    }
                }
            }
        }
        catch {
            Write-Verbose ('Python launcher query failed: {0}' -f $_.Exception.Message)
        }
        finally {
            $ErrorActionPreference = $previousEap
        }
    }

    $pythonCommands = @(
        Get-Command -Name @('python', 'python3') -CommandType Application -All -ErrorAction SilentlyContinue
    )
    $visitedPaths = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($cmd in $pythonCommands) {
        if ($null -eq $cmd -or [string]::IsNullOrWhiteSpace($cmd.Source)) {
            continue
        }
        if (Test-WindowsStoreStubPath -ExecutablePath $cmd.Source) {
            continue
        }
        if (-not $visitedPaths.Add($cmd.Source)) {
            continue
        }
        $pyVer = Get-ToolVersion -ExecutablePath $cmd.Source -Arguments @('--version')
        if ($null -ne $pyVer -and -not $discovered.Contains($pyVer)) {
            $discovered.Add($pyVer)
        }
    }

    $sorted = @(
        $discovered |
            Sort-Object -Property @{ Expression = { [version](ConvertFrom-VersionText -RawText $_) }; Descending = $true }
    )
    return $sorted
}

function ConvertFrom-WslList {
    param(
        [Parameter(Mandatory = $false)]
        [AllowEmptyString()]
        [string]$RawOutput
    )

    if ([string]::IsNullOrWhiteSpace($RawOutput)) {
        return @()
    }

    # wsl.exe emits UTF-16LE text on Windows pipes, inserting NUL chars when decoded as ANSI/UTF-8.
    $cleaned = ($RawOutput -replace "`0", '') -replace "`r", ''
    $distributions = [System.Collections.Generic.List[object]]::new()

    foreach ($line in ($cleaned -split "`n")) {
        $trimmed = $line.Trim()
        if ([string]::IsNullOrWhiteSpace($trimmed)) {
            continue
        }
        if ($trimmed -match '^(\*?)\s*(.+?)\s+(\S+)\s+([12])$') {
            $isDefault = ($Matches[1] -eq '*')
            $distroName = $Matches[2].Trim()
            $distroState = $Matches[3].Trim()
            $wslVersion = [int]$Matches[4]
            $distributions.Add([PSCustomObject]@{
                    name      = $distroName
                    state     = $distroState
                    version   = $wslVersion
                    isDefault = $isDefault
                })
        }
    }

    return $distributions.ToArray()
}

function Get-WindowsEnvironmentReport {
    param()

    $checks = [System.Collections.Generic.List[object]]::new()
    $missingRequired = [System.Collections.Generic.List[string]]::new()
    $missingOptional = [System.Collections.Generic.List[string]]::new()
    $incompatibleTools = [System.Collections.Generic.List[string]]::new()

    # -----------------------------------------------------------------------
    # 1) Windows OS version & system architecture
    # -----------------------------------------------------------------------
    $isWindowsPlatform = ([System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT)
    $is64BitOs = [System.Environment]::Is64BitOperatingSystem
    $procArch = if ([string]::IsNullOrWhiteSpace($env:PROCESSOR_ARCHITECTURE)) { 'UNKNOWN' } else { $env:PROCESSOR_ARCHITECTURE }

    if (-not $isWindowsPlatform) {
        $msg = 'Host is not running Microsoft Windows (Win32NT).'
        $detail = @{ platform = [System.Environment]::OSVersion.Platform.ToString(); arch = $procArch }
        $checks.Add((ConvertTo-CheckRecord -Name 'windows-os' -Status 'FAIL' -Category 'windows' -Message $msg -Detail $detail))
    }
    else {
        try {
            $osInfo = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
            $buildNumber = [int]$osInfo.BuildNumber
            $osDetail = [PSCustomObject]@{
                caption      = $osInfo.Caption
                version      = $osInfo.Version
                build        = $buildNumber
                arch         = $procArch
                is64Bit      = $is64BitOs
                minimumBuild = 19041
            }

            if (-not $is64BitOs) {
                $msg = '32-bit Windows ({0}) is unsupported; 64-bit Windows 10 2004+ or Windows 11 required.' -f $procArch
                $checks.Add((ConvertTo-CheckRecord -Name 'windows-os' -Status 'FAIL' -Category 'windows' -Message $msg -Detail $osDetail))
            }
            elseif ($buildNumber -ge 19041) {
                $msg = '{0} (version {1}, build {2}, {3})' -f $osInfo.Caption, $osInfo.Version, $buildNumber, $procArch
                $checks.Add((ConvertTo-CheckRecord -Name 'windows-os' -Status 'PASS' -Category 'windows' -Message $msg -Detail $osDetail))
            }
            elseif ($buildNumber -ge 18362) {
                $msg = '{0} build {1} -- upgrade to build 19041+ recommended for full WSL2 support.' -f $osInfo.Caption, $buildNumber
                $checks.Add((ConvertTo-CheckRecord -Name 'windows-os' -Status 'WARN' -Category 'windows' -Message $msg -Detail $osDetail))
            }
            else {
                $msg = '{0} build {1} is below minimum supported build 18362.' -f $osInfo.Caption, $buildNumber
                $checks.Add((ConvertTo-CheckRecord -Name 'windows-os' -Status 'FAIL' -Category 'windows' -Message $msg -Detail $osDetail))
            }
        }
        catch {
            $msg = 'Failed to query Win32_OperatingSystem: {0}' -f $_.Exception.Message
            $checks.Add((ConvertTo-CheckRecord -Name 'windows-os' -Status 'FAIL' -Category 'windows' -Message $msg -Detail $null))
        }
    }

    # -----------------------------------------------------------------------
    # 2) PowerShell edition & version + pwsh availability
    # -----------------------------------------------------------------------
    $currentPsVersion = $PSVersionTable.PSVersion.ToString()
    $currentPsEdition = if ($null -ne $PSVersionTable.PSEdition) { $PSVersionTable.PSEdition.ToString() } else { 'Desktop' }
    $pwshCmd = Get-Command -Name 'pwsh' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    $pwshVersion = if ($null -ne $pwshCmd) { Get-ToolVersion -ExecutablePath $pwshCmd.Source -Arguments @('--version') } else { $null }

    $psDetail = [PSCustomObject]@{
        edition        = $currentPsEdition
        currentVersion = $currentPsVersion
        pwshAvailable  = ($null -ne $pwshCmd)
        pwshVersion    = $pwshVersion
        recommendedMin = '7.2'
    }

    if (Test-VersionFloor -Version $currentPsVersion -Minimum '7.2') {
        $msg = 'PowerShell {0} ({1}) meets recommended >= 7.2.' -f $currentPsVersion, $currentPsEdition
        $checks.Add((ConvertTo-CheckRecord -Name 'powershell' -Status 'PASS' -Category 'toolchain' -Message $msg -Detail $psDetail))
    }
    elseif (Test-VersionFloor -Version $currentPsVersion -Minimum '5.1') {
        $msg = 'PowerShell {0} ({1}) works in read-only mode; PowerShell 7.2+ recommended.' -f $currentPsVersion, $currentPsEdition
        $checks.Add((ConvertTo-CheckRecord -Name 'powershell' -Status 'WARN' -Category 'toolchain' -Message $msg -Detail $psDetail))
    }
    else {
        $msg = 'PowerShell {0} is older than minimum 5.1.' -f $currentPsVersion
        $checks.Add((ConvertTo-CheckRecord -Name 'powershell' -Status 'FAIL' -Category 'toolchain' -Message $msg -Detail $psDetail))
    }

    # -----------------------------------------------------------------------
    # 3) Python installations & AI-2027 version compatibility
    # -----------------------------------------------------------------------
    $pyVersions = @(Get-PythonInstallation)
    if ($pyVersions.Count -eq 0) {
        $missingRequired.Add('python')
        $pyMissingDetail = [PSCustomObject]@{
            present           = $false
            highestVersion    = $null
            availableVersions = [string[]]@()
            minimum           = '3.11'
            compatible        = $false
            action            = 'none'
        }
        $msg = 'Python not found (Windows Store stubs ignored). Python 3.11+ required for AI-2027.'
        $checks.Add((ConvertTo-CheckRecord -Name 'python' -Status 'FAIL' -Category 'requirements' -Message $msg -Detail $pyMissingDetail))
    }
    else {
        $bestPy = $pyVersions[0]
        $pyCompatible311 = Test-VersionFloor -Version $bestPy -Minimum '3.11'
        $pyCompatible310 = Test-VersionFloor -Version $bestPy -Minimum '3.10'
        $pyDetail = [PSCustomObject]@{
            present           = $true
            highestVersion    = $bestPy
            availableVersions = [string[]]$pyVersions
            minimum           = '3.11'
            compatible        = $pyCompatible311
            action            = 'skip-existing'
        }

        if ($pyCompatible311) {
            $msg = 'Python {0} available (all detected: {1}); meets >= 3.11.' -f $bestPy, ($pyVersions -join ', ')
            $checks.Add((ConvertTo-CheckRecord -Name 'python' -Status 'PASS' -Category 'requirements' -Message $msg -Detail $pyDetail))
        }
        elseif ($pyCompatible310) {
            $incompatibleTools.Add('python')
            $msg = 'Python {0} supports stdlib kernel, but python-2027 requires >= 3.11.' -f $bestPy
            $checks.Add((ConvertTo-CheckRecord -Name 'python' -Status 'WARN' -Category 'requirements' -Message $msg -Detail $pyDetail))
        }
        else {
            $incompatibleTools.Add('python')
            $msg = 'Python {0} is older than AI-2027 minimum 3.11.' -f $bestPy
            $checks.Add((ConvertTo-CheckRecord -Name 'python' -Status 'FAIL' -Category 'requirements' -Message $msg -Detail $pyDetail))
        }
    }

    # -----------------------------------------------------------------------
    # 4) AI-2027 required & optional CLI tools (never reinstall existing)
    # -----------------------------------------------------------------------
    $toolSpecs = @(
        [PSCustomObject]@{ Name = 'git';    Arguments = @('--version'); Min = '2.30'; Rec = '2.30'; Required = $true;  Purpose = 'repository & CI operations' }
        [PSCustomObject]@{ Name = 'node';   Arguments = @('--version'); Min = '18.0'; Rec = '20.0'; Required = $false; Purpose = 'Apps Script watcher & Worker tests' }
        [PSCustomObject]@{ Name = 'uv';     Arguments = @('--version'); Min = '0.4';  Rec = '0.5';  Required = $false; Purpose = 'python-2027 fast package workflow' }
        [PSCustomObject]@{ Name = 'docker'; Arguments = @('--version'); Min = '24.0'; Rec = '24.0'; Required = $false; Purpose = 'local self-hosted stack (infra/self-host)' }
        [PSCustomObject]@{ Name = 'ollama'; Arguments = @('--version'); Min = '0.1';  Rec = '0.5';  Required = $false; Purpose = 'local zero-cost LLM inference' }
    )

    foreach ($spec in $toolSpecs) {
        $resolvedCmd = Get-Command -Name $spec.Name -CommandType Application -ErrorAction SilentlyContinue |
            Where-Object -FilterScript { -not (Test-WindowsStoreStubPath -ExecutablePath $_.Source) } |
            Select-Object -First 1

        if ($null -eq $resolvedCmd) {
            $absentDetail = [PSCustomObject]@{
                present    = $false
                version    = $null
                minimum    = $spec.Min
                required   = $spec.Required
                compatible = $false
                action     = 'none'
            }
            if ($spec.Required) {
                $missingRequired.Add($spec.Name)
                $msg = '{0} not found -- required for {1} (not auto-installed).' -f $spec.Name, $spec.Purpose
                $checks.Add((ConvertTo-CheckRecord -Name $spec.Name -Status 'FAIL' -Category 'requirements' -Message $msg -Detail $absentDetail))
            }
            else {
                $missingOptional.Add($spec.Name)
                $msg = '{0} not found -- optional for {1} (not auto-installed).' -f $spec.Name, $spec.Purpose
                $checks.Add((ConvertTo-CheckRecord -Name $spec.Name -Status 'WARN' -Category 'requirements' -Message $msg -Detail $absentDetail))
            }
            continue
        }

        $detectedVer = Get-ToolVersion -ExecutablePath $resolvedCmd.Source -Arguments $spec.Arguments
        if ($null -eq $detectedVer) {
            $unparsedDetail = [PSCustomObject]@{
                present    = $true
                version    = $null
                minimum    = $spec.Min
                required   = $spec.Required
                compatible = $false
                action     = 'skip-existing'
            }
            $msg = '{0} is present but its version string could not be parsed (existing binary left untouched).' -f $spec.Name
            $checks.Add((ConvertTo-CheckRecord -Name $spec.Name -Status 'WARN' -Category 'requirements' -Message $msg -Detail $unparsedDetail))
            continue
        }

        $meetsMin = Test-VersionFloor -Version $detectedVer -Minimum $spec.Min
        $meetsRec = Test-VersionFloor -Version $detectedVer -Minimum $spec.Rec
        $toolDetail = [PSCustomObject]@{
            present     = $true
            version     = $detectedVer
            minimum     = $spec.Min
            recommended = $spec.Rec
            required    = $spec.Required
            compatible  = $meetsMin
            action      = 'skip-existing'
        }

        if ($meetsRec) {
            $msg = '{0} {1} (>= {2}); existing installation kept as-is.' -f $spec.Name, $detectedVer, $spec.Rec
            $checks.Add((ConvertTo-CheckRecord -Name $spec.Name -Status 'PASS' -Category 'requirements' -Message $msg -Detail $toolDetail))
        }
        elseif ($meetsMin) {
            $msg = '{0} {1} meets minimum {2}; >= {3} recommended (not reinstalled).' -f $spec.Name, $detectedVer, $spec.Min, $spec.Rec
            $checks.Add((ConvertTo-CheckRecord -Name $spec.Name -Status 'WARN' -Category 'requirements' -Message $msg -Detail $toolDetail))
        }
        elseif ($spec.Required) {
            $incompatibleTools.Add($spec.Name)
            $msg = '{0} {1} is below required minimum {2}.' -f $spec.Name, $detectedVer, $spec.Min
            $checks.Add((ConvertTo-CheckRecord -Name $spec.Name -Status 'FAIL' -Category 'requirements' -Message $msg -Detail $toolDetail))
        }
        else {
            $incompatibleTools.Add($spec.Name)
            $msg = '{0} {1} is below recommended minimum {2} (optional tool).' -f $spec.Name, $detectedVer, $spec.Min
            $checks.Add((ConvertTo-CheckRecord -Name $spec.Name -Status 'WARN' -Category 'requirements' -Message $msg -Detail $toolDetail))
        }
    }

    # -----------------------------------------------------------------------
    # 5) Hardware resources: disk space, RAM, CPU cores
    # -----------------------------------------------------------------------
    if ($isWindowsPlatform) {
        try {
            $systemDrive = if ([string]::IsNullOrWhiteSpace($env:SystemDrive)) { 'C:' } else { $env:SystemDrive }
            $diskCim = Get-CimInstance -ClassName Win32_LogicalDisk -Filter ("DeviceID='{0}'" -f $systemDrive) -ErrorAction Stop
            $osMemCim = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
            $cpuList = @(Get-CimInstance -ClassName Win32_Processor -ErrorAction Stop)

            $freeDiskGB = [math]::Round(($diskCim.FreeSpace / 1GB), 2)
            $totalDiskGB = [math]::Round(($diskCim.Size / 1GB), 2)
            $totalRamGB = [math]::Round(($osMemCim.TotalVisibleMemorySize / 1MB), 2)
            $freeRamGB = [math]::Round(($osMemCim.FreePhysicalMemory / 1MB), 2)
            $cpuModel = if ($cpuList.Count -gt 0 -and -not [string]::IsNullOrWhiteSpace($cpuList[0].Name)) { $cpuList[0].Name.Trim() } else { 'Unknown CPU' }
            $physicalCores = [int]($cpuList | Measure-Object -Property NumberOfCores -Sum).Sum
            $logicalCores = [int]($cpuList | Measure-Object -Property NumberOfLogicalProcessors -Sum).Sum

            $hwDetail = [PSCustomObject]@{
                systemDrive         = $systemDrive
                freeDiskGB          = $freeDiskGB
                totalDiskGB         = $totalDiskGB
                totalRamGB          = $totalRamGB
                freeRamGB           = $freeRamGB
                cpuModel            = $cpuModel
                physicalCores       = $physicalCores
                logicalProcessors   = $logicalCores
                lowRamOllamaProfile = ($totalRamGB -lt 8.0)
            }

            if ($freeDiskGB -lt 2.0 -or $totalRamGB -lt 2.0) {
                $msg = 'Insufficient resources: {0} GB free disk on {1}, {2} GB total RAM.' -f $freeDiskGB, $systemDrive, $totalRamGB
                $checks.Add((ConvertTo-CheckRecord -Name 'hardware' -Status 'FAIL' -Category 'hardware' -Message $msg -Detail $hwDetail))
            }
            elseif ($freeDiskGB -lt 10.0 -or $totalRamGB -lt 4.0) {
                $msg = 'Constrained resources: {0} GB free on {1}, {2} GB RAM ({3} GB free), {4} logical cores.' -f $freeDiskGB, $systemDrive, $totalRamGB, $freeRamGB, $logicalCores
                $checks.Add((ConvertTo-CheckRecord -Name 'hardware' -Status 'WARN' -Category 'hardware' -Message $msg -Detail $hwDetail))
            }
            else {
                $msg = '{0} GB free on {1} (of {2} GB), {3} GB RAM ({4} GB free), {5} ({6}C/{7}T).' -f $freeDiskGB, $systemDrive, $totalDiskGB, $totalRamGB, $freeRamGB, $cpuModel, $physicalCores, $logicalCores
                $checks.Add((ConvertTo-CheckRecord -Name 'hardware' -Status 'PASS' -Category 'hardware' -Message $msg -Detail $hwDetail))
            }
        }
        catch {
            $msg = 'Could not query full hardware metrics: {0}' -f $_.Exception.Message
            $checks.Add((ConvertTo-CheckRecord -Name 'hardware' -Status 'WARN' -Category 'hardware' -Message $msg -Detail $null))
        }
    }

    # -----------------------------------------------------------------------
    # 6) WSL2 & Linux distribution inspection (strictly passive, no install)
    # -----------------------------------------------------------------------
    $wslCommand = Get-Command -Name 'wsl.exe' -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -eq $wslCommand) {
        $wslAbsentDetail = [PSCustomObject]@{
            wslPresent    = $false
            wsl2Detected  = $false
            autoModified  = $false
            distributions = @()
        }
        $msg = 'wsl.exe not found -- WSL2 is optional and Windows components are never auto-enabled.'
        $checks.Add((ConvertTo-CheckRecord -Name 'wsl2' -Status 'WARN' -Category 'wsl' -Message $msg -Detail $wslAbsentDetail))
    }
    else {
        $previousEap = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $wslRaw = & wsl.exe --list --verbose 2>&1 | Out-String
            $distros = @(ConvertFrom-WslList -RawOutput $wslRaw)
            $wsl2Distros = @($distros | Where-Object -FilterScript { $_.version -eq 2 })

            $wslDetail = [PSCustomObject]@{
                wslPresent    = $true
                wsl2Detected  = ($wsl2Distros.Count -gt 0)
                autoModified  = $false
                distributions = $distros
            }

            if ($wsl2Distros.Count -gt 0) {
                $distroNames = ($wsl2Distros | ForEach-Object -Process { '{0} ({1})' -f $_.name, $_.state }) -join ', '
                $msg = 'WSL2 active with Linux distribution(s): {0}.' -f $distroNames
                $checks.Add((ConvertTo-CheckRecord -Name 'wsl2' -Status 'PASS' -Category 'wsl' -Message $msg -Detail $wslDetail))
            }
            elseif ($distros.Count -gt 0) {
                $distroNames = ($distros | ForEach-Object -Process { '{0} (WSL{1})' -f $_.name, $_.version }) -join ', '
                $msg = 'WSL1 distribution(s) detected ({0}); WSL2 recommended -- not auto-upgraded.' -f $distroNames
                $checks.Add((ConvertTo-CheckRecord -Name 'wsl2' -Status 'WARN' -Category 'wsl' -Message $msg -Detail $wslDetail))
            }
            else {
                $msg = 'wsl.exe is present, but no Linux distribution is installed (not auto-installed).'
                $checks.Add((ConvertTo-CheckRecord -Name 'wsl2' -Status 'WARN' -Category 'wsl' -Message $msg -Detail $wslDetail))
            }
        }
        catch {
            $wslErrDetail = [PSCustomObject]@{
                wslPresent    = $true
                wsl2Detected  = $false
                autoModified  = $false
                distributions = @()
            }
            $msg = 'Passive WSL query did not return distributions: {0}' -f $_.Exception.Message
            $checks.Add((ConvertTo-CheckRecord -Name 'wsl2' -Status 'WARN' -Category 'wsl' -Message $msg -Detail $wslErrDetail))
        }
        finally {
            $ErrorActionPreference = $previousEap
        }
    }

    # -----------------------------------------------------------------------
    # 7) Security posture & responsibility boundaries
    # -----------------------------------------------------------------------
    $isElevated = $false
    if ($isWindowsPlatform) {
        try {
            $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
            $principal = [Security.Principal.WindowsPrincipal]::new($identity)
            $isElevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
        }
        catch {
            Write-Verbose ('Could not inspect WindowsIdentity elevation: {0}' -f $_.Exception.Message)
        }
    }

    $privDetail = [PSCustomObject]@{
        currentShellElevated = $isElevated
        elevationRequested   = $false
    }
    $privMsg = 'Read-only mode requires no Administrator privileges and never elevates (currentShellElevated={0}).' -f $isElevated
    $checks.Add((ConvertTo-CheckRecord -Name 'privileges' -Status 'PASS' -Category 'security' -Message $privMsg -Detail $privDetail))

    $guaranteeDetail = [PSCustomObject]@{
        mode               = 'read-only'
        secretsExposed     = 0
        paidOperations     = 0
        wslAutoProvisioned = $false
        rdpAutoConfigured  = $false
    }
    $guaranteeMsg = 'Read-only inspection: zero installs, zero secret reads, zero paid operations, WSL/RDP auto-execution disabled.'
    $checks.Add((ConvertTo-CheckRecord -Name 'read-only-guarantees' -Status 'PASS' -Category 'security' -Message $guaranteeMsg -Detail $guaranteeDetail))

    # -----------------------------------------------------------------------
    # Summary & overall status (PASS / WARN / FAIL)
    # -----------------------------------------------------------------------
    $passCount = @($checks | Where-Object -FilterScript { $_.status -eq 'PASS' }).Count
    $warnCount = @($checks | Where-Object -FilterScript { $_.status -eq 'WARN' }).Count
    $failCount = @($checks | Where-Object -FilterScript { $_.status -eq 'FAIL' }).Count

    $overallStatus = if ($failCount -gt 0) {
        'FAIL'
    }
    elseif ($warnCount -gt 0) {
        'WARN'
    }
    else {
        'PASS'
    }

    return [PSCustomObject]@{
        tool         = 'setup_windows_environment'
        mode         = 'read-only'
        generatedAt  = [DateTime]::UtcNow.ToString('o')
        host         = if ([string]::IsNullOrWhiteSpace($env:COMPUTERNAME)) { 'unknown' } else { $env:COMPUTERNAME }
        overall      = $overallStatus
        summary      = [PSCustomObject]@{
            pass  = $passCount
            warn  = $warnCount
            fail  = $failCount
            total = $checks.Count
        }
        requirements = [PSCustomObject]@{
            requiredTools      = [string[]]@('python', 'git')
            optionalTools      = [string[]]@('node', 'uv', 'docker', 'ollama')
            missingRequired    = [string[]]@($missingRequired.ToArray())
            missingOptional    = [string[]]@($missingOptional.ToArray())
            incompatible       = [string[]]@($incompatibleTools.ToArray())
            reinstallPerformed = $false
        }
        checks       = @($checks.ToArray())
    }
}

if ($NoExecute) {
    return
}

$reportObject = Get-WindowsEnvironmentReport
$reportJson = $reportObject | ConvertTo-Json -Depth 6

if (-not [string]::IsNullOrWhiteSpace($ReportPath)) {
    $resolvedReportPath = if ([System.IO.Path]::IsPathRooted($ReportPath)) {
        $ReportPath
    }
    else {
        Join-Path -Path (Get-Location).ProviderPath -ChildPath $ReportPath
    }
    $reportParentDir = Split-Path -Path $resolvedReportPath -Parent
    if (-not [string]::IsNullOrWhiteSpace($reportParentDir) -and -not (Test-Path -LiteralPath $reportParentDir)) {
        [System.IO.Directory]::CreateDirectory($reportParentDir) | Out-Null
    }
    [System.IO.File]::WriteAllText(
        $resolvedReportPath,
        $reportJson + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
    Write-Verbose ('JSON report written to {0}' -f $resolvedReportPath)
}

Write-Output $reportJson

$shouldFailExit = ($reportObject.overall -eq 'FAIL') -or ($FailOnWarn.IsPresent -and $reportObject.overall -eq 'WARN')
exit $(if ($shouldFailExit) { 1 } else { 0 })
