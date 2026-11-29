# test_setup_windows_environment.Tests.ps1
#
# Real Pester tests for scripts/setup_windows_environment.ps1.
# Run on Windows (CI: windows-latest) with Pester 5+ and PSScriptAnalyzer:
#   pwsh -NoProfile -Command "Invoke-Pester scripts/test_setup_windows_environment.Tests.ps1"
#
# These tests prove the PR gates:
#   - read-only (no install/enable/dism/wsl-install/Set-ExecutionPolicy/Start-Process)
#   - zero secret leakage (never writes $env: secrets to output)
#   - valid JSON report with overall status and exit code in {0,1}
#   - no main-modifying / paid cloud operations
#   - PSScriptAnalyzer clean (Error/Warning)

Describe 'setup_windows_environment.ps1' {
    BeforeAll {
        $script:ScriptPath = Join-Path $PSScriptRoot 'setup_windows_environment.ps1'
        $script:Source = Get-Content -Raw -Path $script:ScriptPath
    }

    It 'is read-only: contains no install/enable/dism/wsl-install/Set-ExecutionPolicy/Start-Process' {
        $forbidden = @(
            'Install-Module', 'Install-Package', 'Install-WindowsFeature',
            'Enable-WindowsOptionalFeature', 'Disable-WindowsOptionalFeature',
            'dism.exe', 'dism ', 'wsl --install', 'wsl --set-default-version',
            'Set-ExecutionPolicy', 'Start-Process', 'Register-WindowsDeveloperMode'
        )
        foreach ($f in $forbidden) {
            $Source | Should -Not -BeLike "*$f*"
        }
    }

    It 'leaks no secrets: never writes $env: secrets to output' {
        $Source | Should -Not -BeLike '*Write-Output $env:*'
        $Source | Should -Not -BeLike '*Write-Host $env:*'
        $secretNames = @(
            'SUPABASE_SERVICE_ROLE_KEY', 'SUPABASE_ANON_KEY', 'GEMINI_API_KEY',
            'OPENROUTER_API_KEY', 'RENDER_API_KEY', 'E2B_API_KEY', 'DASHSCOPE_API_KEY'
        )
        foreach ($s in $secretNames) {
            $Source | Should -Not -BeLike "*Write-Output *$s*"
            $Source | Should -Not -BeLike "*Write-Host *$s*"
        }
    }

    It 'produces a valid JSON report with overall status and exit code in {0,1}' {
        $out = & pwsh -NoProfile -File $script:ScriptPath 2>$null
        $json = ($out -join "`n") | ConvertFrom-Json
        $json.tool  | Should -Be 'setup_windows_environment'
        $json.mode  | Should -Be 'read-only'
        $json.overall | Should -BeIn @('PASS', 'WARN', 'FAIL')
        $json.checks  | Should -BeOfType ([System.Array])
        $json.checks.Count | Should -BeGreaterThan 0
        $json.summary.fail | Should -BeOfType ([int])
        $json.summary.pass | Should -BeOfType ([int])
        $LASTEXITCODE | Should -BeIn @(0, 1)
    }

    It 'does not modify main or perform paid cloud operations' {
        $Source | Should -Not -BeLike '*git push*'
        $Source | Should -Not -BeLike '*git checkout main*'
        $Source | Should -Not -BeLike '*az *'
        $Source | Should -Not -BeLike '*aws *'
        $Source | Should -Not -BeLike '*gcloud*'
        $Source | Should -Not -BeLike '*vercel*'
        $Source | Should -Not -BeLike '*supabase link*'
    }

    It 'passes PSScriptAnalyzer with no Error/Warning' -Tag 'analyzer' {
        if (-not (Get-Module -ListAvailable PSScriptAnalyzer)) {
            Set-ItResult -Skipped -Because 'PSScriptAnalyzer not installed in this environment'
            return
        }
        $issues = Invoke-ScriptAnalyzer -Path $script:ScriptPath -Severity @('Error', 'Warning')
        $issues | ForEach-Object { Write-Warning ('{0}: {1}' -f $_.RuleName, $_.Message) }
        $issues | Should -BeNullOrEmpty
    }
}
