# Installs local-library on Windows and its agent skills (local-library, web-search) for pi.
#
# Run it in PowerShell:
#   powershell -ExecutionPolicy Bypass -File install-windows.ps1
# Options:
#   -InstallDir <folder>   where the code is cloned (default: ~\code\local-library)
#   -Agent claude          install the skills for Claude Code instead of pi
#   -SkillsDir <folder>    install the skills into this folder instead
#
# Needs git and Python 3.10 or newer. Running it again updates the code and the skills.

param(
    [string]$InstallDir = (Join-Path $HOME "code\local-library"),
    [ValidateSet("pi", "claude")]
    [string]$Agent = "pi",
    [string]$SkillsDir = ""
)

$ErrorActionPreference = "Stop"
$Repo = "https://github.com/salihyesil59/local-library"

function Invoke-Step([string]$What, [scriptblock]$Command) {
    Write-Host "==> $What" -ForegroundColor Cyan
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "Failed: $What (exit code $LASTEXITCODE)" }
}

# git
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    throw "git was not found. Install it (winget install Git.Git), open a new PowerShell and run this script again."
}

# Python 3.10 or newer: the py launcher first (3.13 if present), then python on the PATH.
$Python = $null
foreach ($candidate in @(@("py", "-3.13"), @("py", "-3"), @("python"))) {
    $exe = $candidate[0]
    $args_ = @($candidate | Select-Object -Skip 1)
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    # A missing version writes to stderr, which "Stop" would turn into an error that ends the script;
    # here it only means: try the next candidate.
    $ErrorActionPreference = "Continue"
    $ok = & $exe @args_ -c "import sys; print(int(sys.version_info >= (3, 10)))" 2>$null
    $ErrorActionPreference = "Stop"
    if ($LASTEXITCODE -eq 0 -and "$ok".Trim() -eq "1") { $Python = $candidate; break }
}
if (-not $Python) {
    throw "Python 3.10 or newer was not found. Install it (winget install Python.Python.3.13), open a new PowerShell and run this script again."
}
$PyExe = $Python[0]
$PyArgs = @($Python | Select-Object -Skip 1)

# Code: clone, or update an earlier clone.
if (Test-Path (Join-Path $InstallDir ".git")) {
    Invoke-Step "Updating $InstallDir" { git -C $InstallDir pull --ff-only }
} else {
    New-Item -ItemType Directory -Force (Split-Path $InstallDir) | Out-Null
    Invoke-Step "Cloning into $InstallDir" { git clone $Repo $InstallDir }
}

# Virtual environment and package.
$Venv = Join-Path $InstallDir ".venv"
if (-not (Test-Path (Join-Path $Venv "Scripts\python.exe"))) {
    Invoke-Step "Creating the virtual environment" { & $PyExe @PyArgs -m venv $Venv }
}
$VenvPython = Join-Path $Venv "Scripts\python.exe"
Invoke-Step "Upgrading pip" { & $VenvPython -m pip install --upgrade pip }
Invoke-Step "Installing local-library" { & $VenvPython -m pip install -e "$InstallDir[all]" }

# Library folder (the default LOCAL_LIBRARY_DIR), so the local-library skill has a place to search.
$LibraryDir = if ($env:LOCAL_LIBRARY_DIR) { $env:LOCAL_LIBRARY_DIR } else { Join-Path $HOME "local-library" }
if (-not (Test-Path $LibraryDir)) {
    New-Item -ItemType Directory -Force $LibraryDir | Out-Null
    Write-Host "Created the library folder $LibraryDir"
}

# Skills.
$Exe = Join-Path $Venv "Scripts\local-library.exe"
if ($SkillsDir) {
    Invoke-Step "Installing the skills into $SkillsDir" { & $Exe skills install --dir $SkillsDir }
} elseif ($Agent -eq "claude") {
    Invoke-Step "Installing the skills for Claude Code" { & $Exe skills install --agent claude }
} else {
    Invoke-Step "Installing the skills for pi" { & $Exe skills install }
}

Write-Host ""
Write-Host "Done." -ForegroundColor Green
Write-Host "Command line: $Exe"
Write-Host "Restart $Agent to load the skills. web-search works now."
Write-Host "For local-library: put your PDF / .docx / .md / .txt files into $LibraryDir, one subfolder per topic, then run:"
Write-Host "  & `"$Exe`" index"
Write-Host "  & `"$Exe`" skills$(if ($Agent -eq 'claude') { ' install --agent claude' } else { ' install' })"
Write-Host "(the second command tells the skill which folders the library has; run it again after adding folders)."
