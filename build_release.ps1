<#
.SYNOPSIS
  Build and publish a TallyFlow update. Every installed copy (v2.0.2+) will
  offer it as "Install now / Later" on its next startup.

.EXAMPLE
  .\build_release.ps1 -Version 2.0.3 -Notes "Fixed bill date import"
  .\build_release.ps1 -Version 2.0.4 -Notes "Critical Tally fix" -Mandatory
  .\build_release.ps1 -Version 2.0.5 -Notes "Test build" -SkipPublish   # build only
  .\build_release.ps1 -Version 2.0.5 -Notes "..." -PublishOnly          # publish an already-built
                                                                       # version (e.g. after a failed upload)

.NOTES
  Requires: Python with requirements + pyinstaller, Inno Setup 6, git signed in
  to GitHub as an account with write access to the repo.
#>
param(
    [Parameter(Mandatory = $true)][string]$Version,
    [string]$Notes = "Bug fixes and improvements.",
    [switch]$Mandatory,
    [switch]$SkipPublish,
    [switch]$PublishOnly
)

$ErrorActionPreference = "Stop"
$Repo   = "thooriga-pravina/TallyFlow"
$Branch = "main"
$Root   = $PSScriptRoot
Set-Location $Root

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Fail($msg) { Write-Host "`n[ERROR] $msg" -ForegroundColor Red; exit 1 }

# --- 1. Validate -------------------------------------------------------------
if ($Version -notmatch '^\d+\.\d+\.\d+$') { Fail "Version must look like 2.0.3" }
$current = (Select-String -Path "src\version.py" -Pattern '__version__ = "(.+)"').Matches[0].Groups[1].Value
$exe = "release\TallyFlow_Universal_Setup_v$Version.exe"
$manifestPath = "release\update.json"
if ($PublishOnly) {
    if ($Version -ne $current) { Fail "-PublishOnly needs the already-built version ($current), not $Version" }
    if (-not (Test-Path $exe) -or -not (Test-Path $manifestPath)) { Fail "$exe or $manifestPath not found - build it first" }
    $built = Get-Content $manifestPath -Raw | ConvertFrom-Json
    if ($built.version -ne $Version -or $built.sha256 -ne (Get-FileHash $exe -Algorithm SHA256).Hash.ToLower()) {
        Fail "$manifestPath does not match $exe - rebuild with -SkipPublish first"
    }
    $Mandatory = [bool]$built.mandatory
    if ($built.notes) { $Notes = $built.notes }
} elseif ([version]$Version -le [version]$current) { Fail "Version $Version must be greater than current $current" }

if (-not $SkipPublish) {
    $branchNow = (git rev-parse --abbrev-ref HEAD).Trim()
    if ($branchNow -ne $Branch) { Fail "Switch to the '$Branch' branch first (currently on '$branchNow')." }
    $dirty = git status --porcelain -- . ':!data' ':!.state'
    if ($dirty) { Fail "Commit or stash your code changes before releasing:`n$($dirty -join "`n")" }
}

$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
          "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
          "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { Fail "Inno Setup 6 not found. Install it: winget install JRSoftware.InnoSetup" }

if (-not $PublishOnly) {
# --- 1b. Tests must pass (includes the undefined-name check) -------------------
Step "Running tests"
python -m pytest -q -p no:warnings
if ($LASTEXITCODE -ne 0) { Fail "Tests failed - fix them before releasing (nothing was built or published)." }

# --- 2. Bump version -----------------------------------------------------------
Step "Setting version $current -> $Version"
$versionFile = @"
"""Single source of truth for the TallyFlow application version.

build_release.ps1 rewrites this file when publishing a new release.
"""

__version__ = "$Version"
"@
[IO.File]::WriteAllText("$Root\src\version.py", $versionFile + "`n")

try {
    # --- 3. Build app + installer ---------------------------------------------
    Step "Building app with PyInstaller"
    python -m PyInstaller tallyflow.spec --clean --noconfirm
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
    if (-not (Get-ChildItem "dist\TallyFlow\_internal\python3*.dll" -ErrorAction SilentlyContinue)) {
        throw "Python DLL missing from dist\TallyFlow\_internal - build is broken"
    }

    Step "Building installer with Inno Setup"
    & $iscc "/DMyAppVersion=$Version" "installer\TallyFlow_Universal_Setup.iss"
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
} catch {
    [IO.File]::WriteAllText("$Root\src\version.py", ($versionFile -replace [regex]::Escape($Version), $current) + "`n")
    Fail "$_ (version reset to $current)"
}

$sha =(Get-FileHash $exe -Algorithm SHA256).Hash.ToLower()
$manifest = [ordered]@{ version = $Version; sha256 = $sha; mandatory = [bool]$Mandatory; notes = $Notes }
[IO.File]::WriteAllText("$Root\$manifestPath", ($manifest | ConvertTo-Json))
Write-Host "Installer: $exe"
Write-Host "SHA-256:   $sha"

if ($SkipPublish) {
    Write-Host "`n[OK] Built v$Version (not published; src\version.py left at $Version)." -ForegroundColor Green
    exit 0
}

# --- 4. Commit + push version bump -----------------------------------------
Step "Committing and pushing version bump"
git add src/version.py
git commit -m "Release v$Version" | Out-Null
git push origin $Branch
if ($LASTEXITCODE -ne 0) { Fail "git push failed" }
}  # end of build steps (skipped with -PublishOnly)

# --- 5. Create GitHub release + upload assets ------------------------------
Step "Publishing GitHub release v$Version"
# Windows PowerShell 5.1 mangles text piped into native commands, so feed git via a file.
$credIn = [IO.Path]::GetTempFileName()
[IO.File]::WriteAllText($credIn, "protocol=https`nhost=github.com`nusername=thooriga-pravina`n`n")
$cred = cmd /c "git credential fill < `"$credIn`""
Remove-Item $credIn -ErrorAction SilentlyContinue
$token = ($cred | Where-Object { $_ -like "password=*" }) -replace '^password=', ''
if (-not $token) { Fail "No GitHub login found. Run 'git push' once to sign in, then re-run." }
$headers = @{ Authorization = "Bearer $token"; Accept = "application/vnd.github+json" }

$tag = "v$Version"
$label = if ($Mandatory) { " (required update)" } else { "" }
$body = @"
Windows installer for TallyFlow v$Version$label.

### What's new
$Notes

### Install
- **Already using TallyFlow v2.0.2 or later?** Just open TallyFlow and click **Install now** when asked.
- **New install:** download **TallyFlow_Universal_Setup_v$Version.exe** below and run it.
"@
$release = Invoke-RestMethod -Method Post -Uri "https://api.github.com/repos/$Repo/releases" -Headers $headers `
    -ContentType "application/json" -Body (@{
        tag_name = $tag; target_commitish = $Branch; name = "TallyFlow Universal Windows Installer $tag"
        body = $body; draft = $true; prerelease = $false } | ConvertTo-Json)

$uploadBase = "https://uploads.github.com/repos/$Repo/releases/$($release.id)/assets"
Invoke-RestMethod -Method Post -Uri "$uploadBase`?name=update.json" -Headers $headers `
    -ContentType "application/json" -InFile $manifestPath | Out-Null
Invoke-RestMethod -Method Post -Uri "$uploadBase`?name=TallyFlow_Universal_Setup_v$Version.exe" -Headers $headers `
    -ContentType "application/octet-stream" -InFile $exe -TimeoutSec 1800 | Out-Null

# Publish only after both files are uploaded, so users never see a half-uploaded release
$release = Invoke-RestMethod -Method Patch -Uri "https://api.github.com/repos/$Repo/releases/$($release.id)" `
    -Headers $headers -ContentType "application/json" -Body (@{ draft = $false } | ConvertTo-Json)

Write-Host "`n[OK] Released $tag$label" -ForegroundColor Green
Write-Host "     $($release.html_url)"
Write-Host "     Users will be offered this update the next time they start TallyFlow."
