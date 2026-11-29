# test_setup_windows_environment.Tests.ps1
#
# Real Pester 5+ test suite for scripts/setup_windows_environment.ps1.
# Exercises static AST gates, unit logic, and live child-process execution:
#   - PSScriptAnalyzer clean (zero Error / Warning findings)
#   - Read-only proven both by AST command allowlist and by zero-file runtime check
#   - Zero secret leakage proven both by AST $env:* allowlist and by canary secrets
#   - Architectural separation (never invokes WSL install, Linux sudo, or RDP scripts)
#   - Windows PowerShell 5.1 + PowerShell 7 compatibility and BOM-free JSON contract

Describe 'setup_windows_environment.ps1' {
    BeforeAll {
        $script:ScriptPath = Join-Path -Path $PSScriptRoot -ChildPath 'setup_windows_environment.ps1'
        $tokens = $null
        $parseErrors = $null
        $script:Ast = [System.Management.Automation.Language.Parser]::ParseFile(
            $script:ScriptPath,
            [ref]$tokens,
            [ref]$parseErrors
        )
        $script:Tokens = @($tokens)
        $script:ParseErrors = @($parseErrors)

        . $script:ScriptPath -NoExecute
    }

    Context 'Static & AST Security Gates' {
        It 'parses with zero PowerShell syntax errors' {
            $script:ParseErrors.Count | Should -Be 0
        }

        It 'passes PSScriptAnalyzer with zero Error or Warning findings' {
            $analyzerModule = Get-Module -ListAvailable -Name PSScriptAnalyzer | Select-Object -First 1
            $analyzerModule | Should -Not -BeNullOrEmpty -Because 'PSScriptAnalyzer is a required PR gate'
            Import-Module -Name PSScriptAnalyzer -ErrorAction Stop
            $findings = @(Invoke-ScriptAnalyzer -Path $script:ScriptPath -Severity @('Error', 'Warning'))
            $formatted = ($findings | ForEach-Object -Process { '{0}:{1} {2} - {3}' -f $_.Line, $_.Column, $_.RuleName, $_.Message }) -join '; '
            $findings.Count | Should -Be 0 -Because ("Expected zero analyzer findings, got: {0}" -f $formatted)
        }

        It 'is read-only by AST: every command is in the non-mutating allowlist and wsl.exe is passive' {
            $allowedCommands = @(
                'ConvertFrom-VersionText',
                'ConvertFrom-WslList',
                'ConvertTo-CheckRecord',
                'ConvertTo-Json',
                'ForEach-Object',
                'Get-CimInstance',
                'Get-Command',
                'Get-Location',
                'Get-PythonInstallation',
                'Get-ToolVersion',
                'Get-WindowsEnvironmentReport',
                'Join-Path',
                'Measure-Object',
                'Out-Null',
                'Out-String',
                'Select-Object',
                'Sort-Object',
                'Split-Path',
                'Test-Path',
                'Test-VersionFloor',
                'Test-WindowsStoreStubPath',
                'Where-Object',
                'Write-Output',
                'Write-Verbose',
                'wsl.exe'
            )

            $commandNodes = @(
                $script:Ast.FindAll(
                    { param($node) $node -is [System.Management.Automation.Language.CommandAst] },
                    $true
                )
            )
            $commandNodes.Count | Should -BeGreaterThan 0

            foreach ($cmdNode in $commandNodes) {
                $cmdName = $cmdNode.GetCommandName()
                if ($null -ne $cmdName) {
                    $allowedCommands | Should -Contain $cmdName
                    if ($cmdName -eq 'wsl.exe') {
                        $wslArgs = @(
                            $cmdNode.CommandElements |
                                Select-Object -Skip 1 |
                                ForEach-Object -Process { $_.Extent.Text }
                        )
                        $wslArgs | Should -Be @('--list', '--verbose')
                    }
                }
            }
        }

        It 'enforces responsibility separation: never calls Linux sudo, RDP, main-branch git, or paid cloud CLIs' {
            $nonCommentText = (
                $script:Tokens |
                    Where-Object -FilterScript { $_.Kind -ne [System.Management.Automation.Language.TokenKind]::Comment } |
                    ForEach-Object -Process { $_.Text }
            ) -join ' '

            $forbiddenIdentifiers = @(
                'setup_linux_sudo',
                'setup_rdp',
                'xrdp',
                'mstsc',
                'TermService',
                'fDenyTSConnections',
                'Enable-WindowsOptionalFeature',
                'Install-WindowsFeature',
                'Set-ExecutionPolicy',
                'Start-Process',
                'RunAs',
                'git push',
                'checkout main',
                'gcloud',
                'vercel',
                'supabase'
            )

            foreach ($item in $forbiddenIdentifiers) {
                $nonCommentText | Should -Not -Match ([regex]::Escape($item))
            }
        }

        It 'reads no secret environment variables in AST (strict $env:* allowlist)' {
            $allowedEnvVars = @('env:COMPUTERNAME', 'env:PROCESSOR_ARCHITECTURE', 'env:SystemDrive')
            $varNodes = @(
                $script:Ast.FindAll(
                    { param($node) $node -is [System.Management.Automation.Language.VariableExpressionAst] },
                    $true
                )
            )
            $envRefs = @(
                $varNodes |
                    Where-Object -FilterScript { $_.VariablePath.IsDriveQualified -and $_.VariablePath.DriveName -eq 'env' } |
                    ForEach-Object -Process { $_.VariablePath.UserPath } |
                    Select-Object -Unique
            )

            foreach ($envRef in $envRefs) {
                $allowedEnvVars | Should -Contain $envRef
            }

            $memberNodes = @(
                $script:Ast.FindAll(
                    { param($node) $node -is [System.Management.Automation.Language.InvokeMemberExpressionAst] },
                    $true
                )
            )
            $memberNames = @($memberNodes | ForEach-Object -Process { $_.Member.Extent.Text })
            $memberNames | Should -Not -Contain 'GetEnvironmentVariable'
            $memberNames | Should -Not -Contain 'GetEnvironmentVariables'
            $memberNames | Should -Not -Contain 'Start'
        }
    }

    Context 'Unit Tests: Helpers & Parsers' {
        It 'extracts and compares semantic versions accurately' {
            (ConvertFrom-VersionText -RawText 'git version 2.47.1.windows.1') | Should -Be '2.47.1'
            (ConvertFrom-VersionText -RawText 'Python 3.12.7') | Should -Be '3.12.7'
            (ConvertFrom-VersionText -RawText 'v20.18.0') | Should -Be '20.18.0'
            (ConvertFrom-VersionText -RawText 'no-digits-here') | Should -BeNullOrEmpty

            (Test-VersionFloor -Version '3.12.7' -Minimum '3.11') | Should -BeTrue
            (Test-VersionFloor -Version '3.10.14' -Minimum '3.11') | Should -BeFalse
            (Test-VersionFloor -Version '2.47.1.windows.1' -Minimum '2.30') | Should -BeTrue
            (Test-VersionFloor -Version '16.20.2' -Minimum '18.0') | Should -BeFalse
            (Test-VersionFloor -Version 'invalid' -Minimum '1.0') | Should -BeFalse
        }

        It 'parses WSL2, WSL1, UTF-16LE NUL-padded, localized, and empty wsl --list --verbose output' {
            $utf16Sample = ("  NAME                   STATE           VERSION`r`n* Ubuntu-22.04           Running         2`r`n  Debian                 Stopped         1`r`n".ToCharArray() -join "`0")
            $parsed = @(ConvertFrom-WslList -RawOutput $utf16Sample)
            $parsed.Count | Should -Be 2
            $parsed[0].name | Should -Be 'Ubuntu-22.04'
            $parsed[0].state | Should -Be 'Running'
            $parsed[0].version | Should -Be 2
            $parsed[0].isDefault | Should -BeTrue
            $parsed[1].name | Should -Be 'Debian'
            $parsed[1].version | Should -Be 1
            $parsed[1].isDefault | Should -BeFalse

            $emptySample = 'Windows Subsystem for Linux has no installed distributions.'
            @(ConvertFrom-WslList -RawOutput $emptySample).Count | Should -Be 0
            @(ConvertFrom-WslList -RawOutput '').Count | Should -Be 0
        }

        It 'filters out Microsoft Store Python App Execution Alias stubs' {
            (Test-WindowsStoreStubPath -ExecutablePath 'C:\Users\dev\AppData\Local\Microsoft\WindowsApps\python.exe') | Should -BeTrue
            (Test-WindowsStoreStubPath -ExecutablePath 'C:\Users\dev\AppData\Local\Microsoft\WindowsApps\python3.exe') | Should -BeTrue
            (Test-WindowsStoreStubPath -ExecutablePath 'C:\hostedtoolcache\windows\Python\3.12.7\x64\python.exe') | Should -BeFalse
            (Test-WindowsStoreStubPath -ExecutablePath '') | Should -BeFalse
        }
    }

    Context 'Live Read-Only Execution, Zero Secret Leakage & Report Contract' {
        It 'emits valid JSON, creates zero files by default, and leaks zero canary secrets' {
            $isolatedDir = Join-Path -Path $TestDrive -ChildPath 'readonly-workdir'
            New-Item -ItemType Directory -Path $isolatedDir -Force | Out-Null

            $canaries = @{
                GEMINI_API_KEY            = 'CANARY_GEMINI_SECRET_998877'
                OPENROUTER_API_KEY        = 'CANARY_OPENROUTER_SECRET_665544'
                SUPABASE_SERVICE_ROLE_KEY = 'CANARY_SUPABASE_SRK_332211'
                GITHUB_TOKEN              = 'ghp_CANARY_GITHUB_TOKEN_11223344'
                RENDER_API_KEY            = 'rnd_CANARY_RENDER_KEY_55667788'
            }
            $savedEnv = @{}
            foreach ($key in $canaries.Keys) {
                $savedEnv[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
                [Environment]::SetEnvironmentVariable($key, $canaries[$key], 'Process')
            }

            Push-Location -LiteralPath $isolatedDir
            try {
                $rawLines = & pwsh -NoProfile -File $script:ScriptPath
                $exitCode = $LASTEXITCODE
                $rawText = ($rawLines -join "`n")

                foreach ($canaryValue in $canaries.Values) {
                    $rawText | Should -Not -Match ([regex]::Escape($canaryValue))
                }

                @(Get-ChildItem -LiteralPath $isolatedDir -Force).Count | Should -Be 0

                $report = $rawText | ConvertFrom-Json
                $report.tool | Should -Be 'setup_windows_environment'
                $report.mode | Should -Be 'read-only'
                @('PASS', 'WARN', 'FAIL') | Should -Contain $report.overall

                $checks = @($report.checks)
                $checks.Count | Should -BeGreaterOrEqual 8
                ($report.summary.pass + $report.summary.warn + $report.summary.fail) | Should -Be $checks.Count
                $report.summary.total | Should -Be $checks.Count
                $report.requirements.reinstallPerformed | Should -BeFalse

                foreach ($chk in $checks) {
                    @('PASS', 'WARN', 'FAIL') | Should -Contain $chk.status
                }

                $categories = @($checks | ForEach-Object -Process { $_.category } | Select-Object -Unique)
                foreach ($expectedCategory in @('windows', 'toolchain', 'requirements', 'hardware', 'wsl', 'security')) {
                    $categories | Should -Contain $expectedCategory
                }

                if ($report.summary.fail -gt 0) {
                    $exitCode | Should -Be 1
                }
                else {
                    $exitCode | Should -Be 0
                }
            }
            finally {
                Pop-Location
                foreach ($key in $canaries.Keys) {
                    [Environment]::SetEnvironmentVariable($key, $savedEnv[$key], 'Process')
                }
            }
        }

        It 'writes BOM-free UTF-8 JSON when -ReportPath is given and honors -FailOnWarn exit code' {
            $reportFile = Join-Path -Path $TestDrive -ChildPath 'out\env-report.json'
            $null = & pwsh -NoProfile -File $script:ScriptPath -ReportPath $reportFile
            $defaultExit = $LASTEXITCODE

            (Test-Path -LiteralPath $reportFile) | Should -BeTrue
            $rawBytes = [System.IO.File]::ReadAllBytes($reportFile)
            $rawBytes.Length | Should -BeGreaterThan 20
            $hasUtf8Bom = ($rawBytes.Length -ge 3 -and $rawBytes[0] -eq 0xEF -and $rawBytes[1] -eq 0xBB -and $rawBytes[2] -eq 0xBF)
            $hasUtf8Bom | Should -BeFalse

            $diskReport = ([System.IO.File]::ReadAllText($reportFile, [System.Text.Encoding]::UTF8)) | ConvertFrom-Json
            $diskReport.tool | Should -Be 'setup_windows_environment'
            @('PASS', 'WARN', 'FAIL') | Should -Contain $diskReport.overall

            if ($diskReport.overall -eq 'WARN') {
                $defaultExit | Should -Be 0
                $null = & pwsh -NoProfile -File $script:ScriptPath -FailOnWarn
                $LASTEXITCODE | Should -Be 1
            }
        }

        It 'maintains documented compatibility with Windows PowerShell 5.1 when present' {
            $winPs = Get-Command -Name 'powershell.exe' -CommandType Application -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if ($null -eq $winPs) {
                Set-ItResult -Skipped -Because 'Windows PowerShell 5.1 (powershell.exe) is not present on this host'
                return
            }

            $ps51Lines = & $winPs.Source -NoProfile -ExecutionPolicy Bypass -File $script:ScriptPath
            $ps51Exit = $LASTEXITCODE
            @(0, 1) | Should -Contain $ps51Exit

            $ps51Report = ($ps51Lines -join "`n") | ConvertFrom-Json
            $ps51Report.tool | Should -Be 'setup_windows_environment'
            $ps51Report.mode | Should -Be 'read-only'
            $psCheck = @($ps51Report.checks | Where-Object -FilterScript { $_.name -eq 'powershell' })[0]
            $psCheck.status | Should -Be 'WARN'
        }
    }
}
