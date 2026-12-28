# SPDX-License-Identifier: GPL-3.0-only
# Windows on ARM (Snapdragon X Elite ARM64 WSL2) launcher for xcode-linux-arm-action.
# On x86_64 Windows hosts, prints Companion Signposting pointing to ShintoKosei/apple-cross-action.

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

function Get-HostArchitecture {
    if ($env:XCODE_ARM_HOST_ARCH) {
        return $env:XCODE_ARM_HOST_ARCH.Trim().ToLowerInvariant()
    }
    try {
        $arch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
        if ($arch) { return $arch }
    } catch {
        # Fallback to PROCESSOR_ARCHITECTURE on older PowerShell runtimes.
    }
    if ($env:PROCESSOR_ARCHITECTURE) {
        return $env:PROCESSOR_ARCHITECTURE.Trim().ToLowerInvariant()
    }
    return "unknown"
}

function Show-CompanionSignposting {
    param([string]$Arch)
    Write-Host "[xcode-arm] Detected Windows host architecture '$Arch' (x86_64 / non-ARM64)." -ForegroundColor Yellow
    Write-Host "iDroid runs unmodified ARM64 Apple binaries natively without CPU emulation and requires"
    Write-Host "Windows on ARM (Snapdragon X Elite ARM64 WSL2) or an aarch64 Linux host."
    Write-Host ""
    Write-Host "Apple Toolchain Alternative Signposting (Recommended on x86_64 Windows):" -ForegroundColor Cyan
    Write-Host "  1. Zero-Mac 5-OS cross-compilation & Swift 100% macros (Pure Native Windows --native or WSL2):"
    Write-Host "     -> ShintoKosei/apple-cross-action (apple-cross / bin/apple-cross.ps1 --native)"
    Write-Host "        https://github.com/ShintoKosei/apple-cross-action"
    Write-Host "  2. Run real Apple OS runtime tests, visual diffs, and .wav audio E2E from x86_64 Windows:"
    Write-Host "     -> Use 'apple-cross remote-test' to dispatch onto free GitHub Actions 'ubuntu-24.04-arm'"
    Write-Host "        runners powered by ShintoKosei/xcode-linux-arm-action and download artifacts locally!"
}

function Invoke-WslPath {
    param(
        [string]$WinPath,
        [string]$Distro
    )
    $resolved = $WinPath
    if (Test-Path -LiteralPath $WinPath) {
        $resolved = (Resolve-Path -LiteralPath $WinPath).Path
    } elseif ($WinPath -match '^[a-zA-Z]:[\\/]' -or $WinPath.StartsWith('.\') -or $WinPath.StartsWith('..\')) {
        $resolved = [System.IO.Path]::GetFullPath($WinPath)
    } else {
        return $WinPath
    }

    $wslArgs = @()
    if ($Distro) { $wslArgs += @("-d", $Distro) }
    $wslArgs += @("--", "wslpath", "-u", $resolved)
    $out = & wsl.exe @wslArgs 2>&1
    if ($LASTEXITCODE -eq 0) {
        return ($out | Select-Object -First 1).ToString().Trim()
    }
    # Fallback for nonexistent leaf paths (for example --output-dir): translate parent and append leaf.
    $parent = Split-Path -Parent $resolved
    $leaf = Split-Path -Leaf $resolved
    if ($parent -and $leaf -and (Test-Path -LiteralPath $parent)) {
        $parentArgs = @()
        if ($Distro) { $parentArgs += @("-d", $Distro) }
        $parentArgs += @("--", "wslpath", "-u", $parent)
        $pOut = & wsl.exe @parentArgs 2>&1
        if ($LASTEXITCODE -eq 0) {
            $wslParent = ($pOut | Select-Object -First 1).ToString().Trim().TrimEnd("/")
            return "$wslParent/$leaf"
        }
    }
    throw "Failed to translate Windows path '$WinPath' via wslpath: $out"
}

function Test-IsWindowsOrDrvFsPath {
    param([string]$Candidate)
    if ($Candidate -match '^[a-zA-Z]:[\\/]' -or $Candidate -match '^/mnt/[a-zA-Z](/|$)') {
        return $true
    }
    return $false
}

# Parse optional --distro / -Distro wrapper flag while forwarding all CLI args verbatim.
$Distro = ""
$ForwardArgs = New-Object System.Collections.Generic.List[string]
$RawArgs = @($args)
for ($i = 0; $i -lt $RawArgs.Count; $i++) {
    $tok = [string]$RawArgs[$i]
    if (($tok -eq "--distro" -or $tok -eq "-Distro") -and ($i + 1 -lt $RawArgs.Count)) {
        $Distro = [string]$RawArgs[$i + 1]
        $i++
        continue
    }
    $ForwardArgs.Add($tok)
}

$Subcommand = ""
foreach ($tok in $ForwardArgs) {
    if (-not $tok.StartsWith("-")) {
        $Subcommand = $tok.ToLowerInvariant()
        break
    }
}

$HostArch = Get-HostArchitecture
$IsArm64 = ($HostArch -eq "arm64" -or $HostArch -eq "aarch64")

if (-not $IsArm64) {
    # Allow pure-Python local audit/upload commands via host Python if invoked directly;
    # otherwise print Companion Signposting pointing to apple-cross-action + remote-test.
    if ($Subcommand -eq "audit-ipa" -or $Subcommand -eq "upload-testflight" -or $Subcommand -eq "visual-diff" -or $Subcommand -eq "extract-ipsw-tbd") {
        $py = Get-Command python -ErrorAction SilentlyContinue
        if (-not $py) { $py = Get-Command python3 -ErrorAction SilentlyContinue }
        if ($py) {
            $env:PYTHONPATH = if ($env:PYTHONPATH) { "$RepoRoot;$($env:PYTHONPATH)" } else { $RepoRoot }
            & $py.Source -m src.local_cli @($ForwardArgs.ToArray())
            exit $LASTEXITCODE
        }
    }
    Show-CompanionSignposting -Arch $HostArch
    exit 1
}

if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    Write-Error "[xcode-arm] wsl.exe not found. Install WSL2 (Ubuntu 24.04 ARM64) on Windows on ARM first."
    exit 1
}

# Path flags whose Windows path values should be translated via wsl.exe wslpath -u.
$PathFlags = @(
    "--app-path",
    "--binary-path",
    "--dsym-path",
    "--output-dir",
    "--project-dir",
    "--ui-script-file",
    "--mobileprovision",
    "--private-key",
    "--ikernel-cache-dir"
)

$TranslatedArgs = New-Object System.Collections.Generic.List[string]
$HasWorkDir = $false

for ($i = 0; $i -lt $ForwardArgs.Count; $i++) {
    $tok = $ForwardArgs[$i]

    # Support --work-dir=<val> as well as --work-dir <val>.
    if ($tok.StartsWith("--work-dir=")) {
        $wdVal = $tok.Substring("--work-dir=".Length)
        if (Test-IsWindowsOrDrvFsPath -Candidate $wdVal) {
            Write-Error (
                "[xcode-arm] Refusing Windows/DrvFS path '$wdVal' for --work-dir. " +
                "iDroid rootfs MUST stay on native WSL2 ext4 under '~/.cache/xcode-linux-arm/'. " +
                "(Input projects/binaries and output .ipa/screenshots/.wav may stay on Windows paths.)"
            )
            exit 1
        }
        $HasWorkDir = $true
        $TranslatedArgs.Add("--work-dir=$wdVal")
        continue
    }

    if ($tok -eq "--work-dir" -and ($i + 1 -lt $ForwardArgs.Count)) {
        $wdVal = $ForwardArgs[$i + 1]
        if (Test-IsWindowsOrDrvFsPath -Candidate $wdVal) {
            Write-Error (
                "[xcode-arm] Refusing Windows/DrvFS path '$wdVal' for --work-dir. " +
                "iDroid rootfs MUST stay on native WSL2 ext4 under '~/.cache/xcode-linux-arm/'. " +
                "(Input projects/binaries and output .ipa/screenshots/.wav may stay on Windows paths.)"
            )
            exit 1
        }
        $HasWorkDir = $true
        $TranslatedArgs.Add($tok)
        $TranslatedArgs.Add($wdVal)
        $i++
        continue
    }

    $matchedEqFlag = $null
    foreach ($pf in $PathFlags) {
        if ($tok.StartsWith("$pf=")) {
            $matchedEqFlag = $pf
            break
        }
    }
    if ($matchedEqFlag) {
        $val = $tok.Substring($matchedEqFlag.Length + 1)
        if ($val -match '^[a-zA-Z]:[\\/]' -or (Test-Path -LiteralPath $val)) {
            $TranslatedArgs.Add("$matchedEqFlag=" + (Invoke-WslPath -WinPath $val -Distro $Distro))
        } else {
            $TranslatedArgs.Add($tok)
        }
        continue
    }

    if (($PathFlags -contains $tok) -and ($i + 1 -lt $ForwardArgs.Count)) {
        $val = $ForwardArgs[$i + 1]
        $TranslatedArgs.Add($tok)
        if ($val -match '^[a-zA-Z]:[\\/]' -or (Test-Path -LiteralPath $val)) {
            $TranslatedArgs.Add((Invoke-WslPath -WinPath $val -Distro $Distro))
        } else {
            $TranslatedArgs.Add($val)
        }
        $i++
        continue
    }

    # Positional path argument for audit-ipa / upload-testflight.
    if (($Subcommand -eq "audit-ipa" -or $Subcommand -eq "upload-testflight") -and
        $tok -ne $Subcommand -and -not $tok.StartsWith("-") -and
        ($tok -match '^[a-zA-Z]:[\\/]' -or (Test-Path -LiteralPath $tok))) {
        $TranslatedArgs.Add((Invoke-WslPath -WinPath $tok -Distro $Distro))
        continue
    }

    $TranslatedArgs.Add($tok)
}

# Enforce native WSL2 ext4 rootfs default under ~/.cache/xcode-linux-arm/work for iDroid commands.
$NeedsExt4WorkDir = ($Subcommand -in @("stage", "run", "test-binary", "boot-and-test"))
if ($NeedsExt4WorkDir -and -not $HasWorkDir) {
    $wslHomeCmd = @()
    if ($Distro) { $wslHomeCmd += @("-d", $Distro) }
    $wslHomeCmd += @("--", "bash", "-lc", 'printf "%s" "$HOME"')
    $wslHome = (& wsl.exe @wslHomeCmd | Select-Object -First 1).ToString().Trim()
    if (-not $wslHome) { $wslHome = "/tmp" }
    $TranslatedArgs.Add("--work-dir")
    $TranslatedArgs.Add("$wslHome/.cache/xcode-linux-arm/work")
}

$WslRepoRoot = Invoke-WslPath -WinPath $RepoRoot -Distro $Distro
$WslCli = "$WslRepoRoot/bin/xcode-linux-arm"

$WslExec = @()
if ($Distro) { $WslExec += @("-d", $Distro) }
$WslExec += @("--", "bash", $WslCli)
$WslExec += $TranslatedArgs.ToArray()

& wsl.exe @WslExec
exit $LASTEXITCODE
