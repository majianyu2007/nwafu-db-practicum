<#
.SYNOPSIS
    Install, update, or uninstall nwafu-db-practicum on Windows (PowerShell 5.1+ and 7+).

.DESCRIPTION
    Supports agents, antigravity, claude, codex, all, or a custom -Target directory.
    Creates a Directory Junction by default (works without Developer Mode or Admin),
    with automatic fallback to -Copy if junction creation fails.

.EXAMPLE
    .\scripts\install.ps1
    .\scripts\install.ps1 -Harness all
    .\scripts\install.ps1 -Harness claude -Copy
    .\scripts\install.ps1 -Update
    .\scripts\install.ps1 -DryRun
    .\scripts\install.ps1 -Uninstall -Harness agents
#>
[CmdletBinding()]
param(
    [ValidateSet('agents', 'antigravity', 'claude', 'codex', 'all')]
    [string]$Harness,

    [string]$Target,

    [switch]$Copy,

    [switch]$Update,

    [switch]$DryRun,

    [switch]$Uninstall,

    [switch]$SkipDoctor,

    [switch]$Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$SkillName = 'nwafu-db-practicum'
$ManagedMarker = '.nwafu-db-practicum-managed'
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = (Resolve-Path (Join-Path $ScriptDir '..')).Path

function Show-Usage {
    @"
Usage: .\scripts\install.ps1 [options]

Options:
  -Harness <name>  agents | antigravity | claude | codex | all
                   Auto-detects existing harness folders if omitted (fallback: agents).
  -Target <dir>    Custom skill directory (appends 'nwafu-db-practicum' if needed).
  -Copy            Copy files instead of creating a Directory Junction.
  -Update          Run 'git pull --ff-only' first (only if working tree is clean).
  -DryRun          Print planned actions without making any changes.
  -Uninstall       Remove installed junction/symlink or verified copy.
  -SkipDoctor      Skip running scripts/doctor.py after install/update.
  -Help            Show this help message.

Harness paths:
  agents       %USERPROFILE%\.agents\skills\nwafu-db-practicum
  antigravity  %USERPROFILE%\.gemini\config\skills\nwafu-db-practicum
  claude       %USERPROFILE%\.claude\skills\nwafu-db-practicum
  codex        %USERPROFILE%\.codex\skills\nwafu-db-practicum
"@ | Write-Host
}

if ($Help) {
    Show-Usage
    exit 0
}

if ($Uninstall -and $Update) {
    Write-Error 'Cannot combine -Uninstall and -Update.'
    exit 2
}

if ($Harness -and $Target) {
    Write-Error 'Use either -Harness or -Target, not both.'
    exit 2
}

function Get-UserHome {
    if ($env:USERPROFILE) { return $env:USERPROFILE }
    if ($HOME) { return $HOME }
    throw 'Could not determine user home directory.'
}

function Format-DisplayPath {
    param([string]$PathValue)
    $userHome = Get-UserHome
    if ($PathValue -eq $userHome) { return '~' }
    if ($PathValue.StartsWith($userHome + [System.IO.Path]::DirectorySeparatorChar, [System.StringComparison]::OrdinalIgnoreCase)) {
        return '~' + $PathValue.Substring($userHome.Length)
    }
    return $PathValue
}

function Get-HarnessRoot {
    param([string]$Name)
    $userHome = Get-UserHome
    switch ($Name) {
        'agents'      { return Join-Path $userHome '.agents' }
        'antigravity' { return Join-Path (Join-Path $userHome '.gemini') 'config' }
        'claude'      { return Join-Path $userHome '.claude' }
        'codex'       { return Join-Path $userHome '.codex' }
        default       { throw "Unknown harness: $Name" }
    }
}

function Get-HarnessDest {
    param([string]$Name)
    $root = Get-HarnessRoot $Name
    return Join-Path (Join-Path $root 'skills') $SkillName
}

function Resolve-CustomTarget {
    param([string]$RawPath)
    $p = $RawPath.Trim()
    if ($p -eq '~') {
        $p = Get-UserHome
    } elseif ($p.StartsWith('~/') -or $p.StartsWith('~\')) {
        $p = Join-Path (Get-UserHome) $p.Substring(2)
    }
    $trimmed = $p.TrimEnd('\', '/')
    if (-not $trimmed) {
        throw "Invalid target path: $RawPath"
    }
    $leaf = Split-Path -Leaf $trimmed
    if ($leaf -ieq $SkillName) {
        return $trimmed
    }
    return Join-Path $trimmed $SkillName
}

function Test-ReparsePoint {
    param([string]$PathValue)
    if (-not (Test-Path -LiteralPath $PathValue)) { return $false }
    $item = Get-Item -LiteralPath $PathValue -Force
    return (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
}

function Remove-ReparsePointSafely {
    param([string]$PathValue)
    # Remove junction/symlink itself without recursing into target contents.
    [System.IO.Directory]::Delete($PathValue, $false)
}

function Test-VerifiedSkillDir {
    param([string]$DirPath)
    $skillFile = Join-Path $DirPath 'SKILL.md'
    if (-not (Test-Path -LiteralPath $skillFile -PathType Leaf)) { return $false }
    $match = Select-String -LiteralPath $skillFile -Pattern '^name:\s*nwafu-db-practicum\s*$' -Quiet
    return [bool]$match
}

function Test-ManagedSkillDir {
    param([string]$DirPath)
    if (-not (Test-VerifiedSkillDir $DirPath)) { return $false }
    $markerFile = Join-Path $DirPath $ManagedMarker
    if (-not (Test-Path -LiteralPath $markerFile -PathType Leaf)) { return $false }
    if (Test-ReparsePoint $markerFile) { return $false }
    $match = Select-String -LiteralPath $markerFile -Pattern '^skill=nwafu-db-practicum$' -Quiet
    return [bool]$match
}

function Get-SkillVersion {
    $gitDir = Join-Path $RepoRoot '.git'
    if (Test-Path -LiteralPath $gitDir) {
        $gitCmd = Get-Command git -ErrorAction SilentlyContinue
        if ($gitCmd) {
            try {
                $rev = (& $gitCmd.Source -C $RepoRoot rev-parse --short HEAD 2>$null)
                if ($LASTEXITCODE -eq 0 -and $rev) {
                    return ([string]$rev).Trim()
                }
            } catch {
            }
        }
    }
    return 'unknown'
}

function Write-ManagedMarker {
    param(
        [string]$DestDir,
        [string]$Mode = 'copy'
    )
    $markerFile = Join-Path $DestDir $ManagedMarker
    $ver = Get-SkillVersion
    $ts = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    $lines = @(
        "skill=$SkillName",
        'managed_by=install.ps1',
        "install_mode=$Mode",
        "version=$ver",
        "installed_at=$ts"
    )
    Set-Content -LiteralPath $markerFile -Value ($lines -join "`n") -Encoding UTF8
}

function Test-SamePath {
    param([string]$A, [string]$B)
    $fullA = [System.IO.Path]::GetFullPath($A).TrimEnd('\', '/')
    $fullB = [System.IO.Path]::GetFullPath($B).TrimEnd('\', '/')
    return [string]::Equals($fullA, $fullB, [System.StringComparison]::OrdinalIgnoreCase)
}

function Copy-SkillTree {
    param([string]$SourceDir, [string]$DestDir)

    $excludeDirs = @(
        '.git', '__pycache__', '.pytest_cache', '.venv', 'venv',
        'node_modules', 'secrets', 'chrome-profile', 'user-data-dir',
        '.vscode', '.idea'
    )
    $excludePatterns = @(
        '*.pyc', '*.pyo', '*.pyd', '.DS_Store', '._*', '.env', '.env.*',
        '*cookies*.json', '*session*.json', 'browser-state.json',
        '*.cookies', '*.pdf', '*.log', '*.tmp', '*.bak', '*.swp', '*.swo',
        '.nwafu-db-practicum-managed'
    )

    $srcFull = [System.IO.Path]::GetFullPath($SourceDir).TrimEnd('\', '/')
    New-Item -ItemType Directory -Path $DestDir -Force | Out-Null

    $items = Get-ChildItem -LiteralPath $srcFull -Recurse -Force
    foreach ($item in $items) {
        $rel = $item.FullName.Substring($srcFull.Length).TrimStart('\', '/')
        $parts = $rel -split '[\\/]'

        $skip = $false
        foreach ($part in $parts) {
            if ($excludeDirs -contains $part) {
                $skip = $true
                break
            }
        }
        if ($skip) { continue }

        if (-not $item.PSIsContainer) {
            foreach ($pat in $excludePatterns) {
                if ($item.Name -like $pat) {
                    $skip = $true
                    break
                }
            }
            if ($skip) { continue }
        }

        $targetPath = Join-Path $DestDir $rel
        if ($item.PSIsContainer) {
            if (-not (Test-Path -LiteralPath $targetPath)) {
                New-Item -ItemType Directory -Path $targetPath -Force | Out-Null
            }
        } else {
            $parentDir = Split-Path -Parent $targetPath
            if (-not (Test-Path -LiteralPath $parentDir)) {
                New-Item -ItemType Directory -Path $parentDir -Force | Out-Null
            }
            Copy-Item -LiteralPath $item.FullName -Destination $targetPath -Force
        }
    }
}

function Invoke-GitUpdate {
    $gitDir = Join-Path $RepoRoot '.git'
    if (-not (Test-Path -LiteralPath $gitDir)) {
        Write-Warning "Not a git repository ($(Format-DisplayPath $RepoRoot)); skipping -Update."
        return
    }
    $gitCmd = Get-Command git -ErrorAction SilentlyContinue
    if (-not $gitCmd) {
        throw 'git is required for -Update.'
    }
    $dirty = & $gitCmd.Source -C $RepoRoot status --porcelain
    if ($dirty) {
        throw "Working tree has uncommitted changes; refusing to run 'git pull --ff-only'."
    }
    if ($DryRun) {
        Write-Host "[dry-run] Would run: git -C `"$(Format-DisplayPath $RepoRoot)`" pull --ff-only"
        return
    }
    Write-Host "Updating repository with 'git pull --ff-only'..."
    & $gitCmd.Source -C $RepoRoot pull --ff-only
    if ($LASTEXITCODE -ne 0) {
        throw "git pull --ff-only failed with exit code $LASTEXITCODE."
    }
}

function Find-PythonInvocation {
    $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCmd) {
        try {
            $null = & $pythonCmd.Source --version 2>&1
            if ($LASTEXITCODE -eq 0) {
                return @{ Exe = $pythonCmd.Source; Args = @() }
            }
        } catch {
            # Ignore WindowsApps store alias stub failures
        }
    }
    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd) {
        try {
            $null = & $pyCmd.Source -3 --version 2>&1
            if ($LASTEXITCODE -eq 0) {
                return @{ Exe = $pyCmd.Source; Args = @('-3') }
            }
        } catch {
        }
    }
    return $null
}

function Install-One {
    param([string]$Dest)
    $displayDest = Format-DisplayPath $Dest
    $displayRepo = Format-DisplayPath $RepoRoot
    $parentDir = Split-Path -Parent $Dest

    if ((Test-SamePath $Dest $RepoRoot) -and (-not (Test-ReparsePoint $Dest))) {
        Write-Warning "Target is the repository root itself ($displayDest); skipping."
        return $false
    }

    if (Test-Path -LiteralPath $Dest) {
        if (Test-ReparsePoint $Dest) {
            $item = Get-Item -LiteralPath $Dest -Force
            $existingTarget = $null
            if ($item.Target) {
                if ($item.Target -is [array]) { $existingTarget = $item.Target[0] } else { $existingTarget = [string]$item.Target }
            }
            if ((-not $Copy) -and $existingTarget -and (Test-SamePath $existingTarget $RepoRoot)) {
                Write-Host "Already linked: $displayDest -> $displayRepo"
                return $true
            }
            if (-not ($existingTarget -and (Test-SamePath $existingTarget $RepoRoot))) {
                Write-Warning "Existing link/junction at $displayDest does not point to this repository ($displayRepo); refusing to overwrite. Please inspect and remove it manually."
                return $false
            }
            if ($DryRun) {
                Write-Host "[dry-run] Would replace existing link/junction: $displayDest"
            } else {
                Remove-ReparsePointSafely $Dest
            }
        } elseif (Test-Path -LiteralPath $Dest -PathType Container) {
            if (Test-VerifiedSkillDir $Dest) {
                if ($Copy) {
                    if (-not (Test-ManagedSkillDir $Dest)) {
                        Write-Warning "Refusing to overwrite $displayDest`: missing ownership marker '$ManagedMarker'. Please verify local changes manually and remove or back up the directory before re-running -Copy."
                        return $false
                    }
                    if ($DryRun) {
                        Write-Host "[dry-run] Would refresh existing managed copy: $displayDest"
                        return $true
                    }
                    Remove-Item -LiteralPath $Dest -Recurse -Force
                } else {
                    Write-Warning "Existing directory found at $displayDest (not a link); refusing to overwrite. Remove it or pass -Copy."
                    return $true
                }
            } else {
                Write-Warning "Non-matching directory exists at $displayDest; refusing to overwrite."
                return $false
            }
        } else {
            Write-Warning "Existing file conflicts with $displayDest; refusing to overwrite."
            return $false
        }
    }

    if ($DryRun) {
        if ($Copy) {
            Write-Host "[dry-run] Would copy $displayRepo -> $displayDest (with $ManagedMarker)"
        } else {
            Write-Host "[dry-run] Would create junction $displayDest -> $displayRepo (fallback: copy)"
        }
        return $true
    }

    if (-not (Test-Path -LiteralPath $parentDir)) {
        New-Item -ItemType Directory -Path $parentDir -Force | Out-Null
    }

    if ($Copy) {
        Copy-SkillTree -SourceDir $RepoRoot -DestDir $Dest
        Write-ManagedMarker -DestDir $Dest -Mode 'copy'
        Write-Host "Copied: $displayRepo -> $displayDest (marker: $ManagedMarker)"
        return $true
    }

    try {
        New-Item -ItemType Junction -Path $Dest -Target $RepoRoot -ErrorAction Stop | Out-Null
        Write-Host "Junction created: $displayDest -> $displayRepo"
        return $true
    } catch {
        Write-Warning "Directory Junction failed ($($_.Exception.Message)). Falling back to copy mode."
        if (Test-Path -LiteralPath $Dest) {
            if (Test-ManagedSkillDir $Dest) {
                Remove-Item -LiteralPath $Dest -Recurse -Force
            } else {
                Write-Warning "Refusing to remove existing unmanaged directory at $displayDest during fallback."
                return $false
            }
        }
        Copy-SkillTree -SourceDir $RepoRoot -DestDir $Dest
        Write-ManagedMarker -DestDir $Dest -Mode 'copy-fallback'
        Write-Host "Copied (fallback): $displayRepo -> $displayDest (marker: $ManagedMarker)"
        return $true
    }
}

function Uninstall-One {
    param([string]$Dest)
    $displayDest = Format-DisplayPath $Dest
    $displayRepo = Format-DisplayPath $RepoRoot

    if ((Test-SamePath $Dest $RepoRoot) -and (-not (Test-ReparsePoint $Dest))) {
        Write-Warning "Refusing to uninstall repository root itself: $displayDest"
        return $false
    }

    if (-not (Test-Path -LiteralPath $Dest)) {
        Write-Host "Not installed: $displayDest"
        return $true
    }

    if (Test-ReparsePoint $Dest) {
        $item = Get-Item -LiteralPath $Dest -Force
        $existingTarget = $null
        if ($item.Target) {
            if ($item.Target -is [array]) { $existingTarget = $item.Target[0] } else { $existingTarget = [string]$item.Target }
        }
        if (-not ($existingTarget -and (Test-SamePath $existingTarget $RepoRoot))) {
            Write-Warning "Refusing to remove link/junction $displayDest`: target does not match this repository ($displayRepo). Please inspect manually."
            return $false
        }
        if ($DryRun) {
            Write-Host "[dry-run] Would remove link/junction: $displayDest"
        } else {
            Remove-ReparsePointSafely $Dest
            Write-Host "Removed link/junction: $displayDest"
        }
        return $true
    }

    if (Test-Path -LiteralPath $Dest -PathType Container) {
        if (Test-ManagedSkillDir $Dest) {
            if ($DryRun) {
                Write-Host "[dry-run] Would remove managed copied skill directory: $displayDest"
            } else {
                Remove-Item -LiteralPath $Dest -Recurse -Force
                Write-Host "Removed directory: $displayDest"
            }
            return $true
        } elseif (Test-VerifiedSkillDir $Dest) {
            Write-Warning "Refusing to remove $displayDest`: missing ownership marker '$ManagedMarker'. Please verify any local modifications manually before deleting."
            return $false
        } else {
            Write-Warning "Directory at $displayDest does not appear to be $SkillName; skipping."
            return $false
        }
    } else {
        Write-Warning "File at $displayDest is not a directory/junction; skipping."
        return $false
    }
}

$Targets = @()
if ($Target) {
    $Targets += (Resolve-CustomTarget $Target)
} elseif ($Harness) {
    if ($Harness -eq 'all') {
        foreach ($h in @('agents', 'antigravity', 'claude', 'codex')) {
            $Targets += (Get-HarnessDest $h)
        }
    } else {
        $Targets += (Get-HarnessDest $Harness)
    }
} else {
    foreach ($h in @('agents', 'antigravity', 'claude', 'codex')) {
        $root = Get-HarnessRoot $h
        if (Test-Path -LiteralPath $root -PathType Container) {
            $Targets += (Get-HarnessDest $h)
        }
    }
    if ($Targets.Count -eq 0) {
        $Targets += (Get-HarnessDest 'agents')
    }
}

if ($Update) {
    Invoke-GitUpdate
}

if ((-not $Uninstall) -and (-not (Test-Path -LiteralPath (Join-Path $RepoRoot 'SKILL.md') -PathType Leaf))) {
    throw "SKILL.md not found in repository root: $(Format-DisplayPath $RepoRoot)"
}

$AnyFailed = $false
foreach ($t in $Targets) {
    if ($Uninstall) {
        if (-not (Uninstall-One -Dest $t)) { $AnyFailed = $true }
    } else {
        if (-not (Install-One -Dest $t)) { $AnyFailed = $true }
    }
}

if ($AnyFailed) {
    exit 1
}

if ((-not $Uninstall) -and (-not $SkipDoctor)) {
    if ($DryRun) {
        Write-Host '[dry-run] Would run: python scripts/doctor.py'
    } else {
        $py = Find-PythonInvocation
        if ($py) {
            Write-Host ''
            $doctorScript = Join-Path (Join-Path $RepoRoot 'scripts') 'doctor.py'
            $callArgs = @()
            $callArgs += $py.Args
            $callArgs += $doctorScript
            & $py.Exe @callArgs
            if ($LASTEXITCODE -ne 0) {
                exit $LASTEXITCODE
            }
        } else {
            Write-Warning 'Neither python nor py -3 found in PATH; skipping scripts/doctor.py.'
        }
    }
}
