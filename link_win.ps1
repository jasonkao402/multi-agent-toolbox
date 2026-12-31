$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Failed = New-Object System.Collections.Generic.List[string]

# File links need a symbolic link, which Windows allows only to an administrator or with Developer Mode on.
# Check once before touching anything, so a run without the right cannot leave half the links in place.
function Test-CanSymlink {
    $probe = Join-Path ([IO.Path]::GetTempPath()) ("link-probe-" + [guid]::NewGuid())
    try {
        New-Item -ItemType File -Path "$probe.target" | Out-Null
        New-Item -ItemType SymbolicLink -Path $probe -Target "$probe.target" | Out-Null
        return $true
    } catch {
        return $false
    } finally {
        foreach ($p in $probe, "$probe.target") {
            if ([IO.File]::Exists($p)) { [IO.File]::Delete($p) }
        }
    }
}

function Link-Item {
    param([string]$Src, [string]$Dst, [bool]$IsDir)

    try {
        if (!(Test-Path $Src)) { throw "source does not exist: $Src" }
        $Parent = Split-Path -Parent $Dst
        if (!(Test-Path $Parent)) { New-Item -ItemType Directory -Path $Parent -Force | Out-Null }

        $Backup = $null
        # Get-Item, not Test-Path: Test-Path says a link to a missing target is not there
        $item = Get-Item $Dst -Force -ErrorAction SilentlyContinue
        if ($item) {
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                # removes the link only, never what it points to, and never stops to ask
                if ($item.PSIsContainer) { [IO.Directory]::Delete($Dst) } else { [IO.File]::Delete($Dst) }
            } else {
                $Backup = "$Dst.bak"
                if (Test-Path $Backup) { throw "$Backup already exists; move it away first" }
                Move-Item $Dst $Backup
            }
        }

        $Type = if ($IsDir) { "Junction" } else { "SymbolicLink" }
        try {
            New-Item -ItemType $Type -Path $Dst -Target $Src | Out-Null
        } catch {
            if ($Backup) { Move-Item $Backup $Dst }  # put the original back where it was
            throw
        }
        Write-Host "Linked $Dst -> $Src"
        if ($Backup) { Write-Host "  the file that was there is now $Backup" }
    } catch {
        Write-Host "FAILED $Dst : $($_.Exception.Message)" -ForegroundColor Red
        $Failed.Add($Dst)
    }
}

if (!(Test-CanSymlink)) {
    Write-Host "Cannot create symbolic links in this session. Turn on Developer Mode" -ForegroundColor Red
    Write-Host "(Settings > Update & Security > For developers), or run this script as administrator." -ForegroundColor Red
    Write-Host "Nothing was changed."
    exit 1
}

function Link-Skills {
    param([string]$SrcDir, [string]$DstDir)
    try {
        $item = Get-Item $DstDir -Force -ErrorAction SilentlyContinue
        if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            # Remove legacy directory link only, never its target.
            [IO.Directory]::Delete($DstDir)
        }
        if (!(Test-Path $DstDir)) { New-Item -ItemType Directory -Path $DstDir -Force | Out-Null }
        Get-ChildItem -Path $SrcDir -Directory | ForEach-Object {
            Link-Item $_.FullName (Join-Path $DstDir $_.Name) $true
        }
    } catch {
        Write-Host "FAILED $DstDir : $($_.Exception.Message)" -ForegroundColor Red
        $Failed.Add($DstDir)
    }
}

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$GeneratedDir = Join-Path $RepoDir ".generated"
$SharedRules = Join-Path $RepoDir "shared\GLOBAL_RULES.md"

function Compose-Instructions {
    param([string]$Persona, [string]$Shared, [string]$OutFile)

    try {
        if (!(Test-Path $Persona)) { throw "persona file does not exist: $Persona" }
        if (!(Test-Path $Shared))  { throw "shared rules file does not exist: $Shared" }

        $Parent = Split-Path -Parent $OutFile
        if (!(Test-Path $Parent)) { New-Item -ItemType Directory -Path $Parent -Force | Out-Null }

        $pText = ([IO.File]::ReadAllText($Persona, [Text.Encoding]::UTF8) -replace "`r`n?", "`n") -replace "[ `t`n]+\z", ""
        $sText = (([IO.File]::ReadAllText($Shared, [Text.Encoding]::UTF8) -replace "`r`n?", "`n") -replace "\A`n+", "") -replace "[ `t`n]+\z", ""
        $combined = $pText + "`n`n" + $sText + "`n"

        $tmp = "$OutFile.tmp.$PID"
        try {
            [IO.File]::WriteAllText($tmp, $combined, $Utf8NoBom)
            Move-Item -LiteralPath $tmp -Destination $OutFile -Force
        } catch {
            if (Test-Path $tmp) { [IO.File]::Delete($tmp) }
            throw
        }
        Write-Host "Composed $OutFile"
        return $true
    } catch {
        Write-Host "FAILED compose $OutFile : $($_.Exception.Message)" -ForegroundColor Red
        $Failed.Add($OutFile)
        return $false
    }
}

# Claude Code
if (Compose-Instructions "$RepoDir\claude\PERSONA.md" $SharedRules "$GeneratedDir\CLAUDE.md") {
    Link-Item "$GeneratedDir\CLAUDE.md" "$env:USERPROFILE\.claude\CLAUDE.md" $false
}
Link-Item "$RepoDir\claude\commands"  "$env:USERPROFILE\.claude\commands"  $true
Link-Item "$RepoDir\claude\agents"    "$env:USERPROFILE\.claude\agents"    $true

# Antigravity
if (Compose-Instructions "$RepoDir\gemini\PERSONA.md" $SharedRules "$GeneratedDir\GEMINI.md") {
    Link-Item "$GeneratedDir\GEMINI.md" "$env:USERPROFILE\.gemini\GEMINI.md" $false
}

# Codex CLI
if (Compose-Instructions "$RepoDir\codex\PERSONA.md" $SharedRules "$GeneratedDir\AGENTS.md") {
    Link-Item "$GeneratedDir\AGENTS.md" "$env:USERPROFILE\.codex\AGENTS.md" $false
}

# Shared skills (per-skill links avoid pulling tool-managed files across tools)
Link-Skills "$RepoDir\skills" "$env:USERPROFILE\.claude\skills"
Link-Skills "$RepoDir\skills" "$env:USERPROFILE\.gemini\config\skills"
Link-Skills "$RepoDir\skills" "$env:USERPROFILE\.codex\skills"

# Tool-specific skills
Link-Skills "$RepoDir\gemini\skills" "$env:USERPROFILE\.gemini\config\skills"

if ($Failed.Count) {
    Write-Host ""
    Write-Host "$($Failed.Count) link(s) failed:" -ForegroundColor Red
    $Failed | ForEach-Object { Write-Host "  $_" -ForegroundColor Red }
    exit 1
}
