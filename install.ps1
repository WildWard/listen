# WildWard Listen installer for Windows. Run it by double-clicking "Install WildWard Listen.bat".
#
# A private Python (via uv) and the app's packages go into this folder. The Perch 2.0 sound model (about 400 MB)
# goes to .cache\kagglehub in the user folder, and a shortcut to the desktop. Nothing is installed system-wide, so
# no admin rights are needed. The README says what to delete to remove it all.
# Needs internet once (about 1 GB in total, including the model). After that it works offline.

param([switch]$NoShortcut, [string]$Desktop)   # used for testing: no desktop shortcut, or one in another folder

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # Invoke-WebRequest is very slow with the progress bar on

$App = Split-Path -Parent $MyInvocation.MyCommand.Path
$Tools = Join-Path $App ".tools"
$UvVersion = "0.12.19"
$Uv = Join-Path $Tools "uv.exe"
$Venv = Join-Path $App ".venv"
$Py = Join-Path $Venv "Scripts\python.exe"

function Step($msg) { Write-Host ""; Write-Host "==> $msg" -ForegroundColor Green }
function Runs($exe) { try { & $exe -c "pass" 2>$null; $LASTEXITCODE -eq 0 } catch { $false } }   # missing or broken: false

Write-Host "WildWard Listen setup" -ForegroundColor Yellow
Write-Host "Installing into $App"

New-Item -ItemType Directory -Force $Tools | Out-Null
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Tools "python"
$env:UV_CACHE_DIR = Join-Path $Tools "cache"
$env:UV_LINK_MODE = "copy"   # folders synced by OneDrive do not allow hard links

if (-not (Test-Path $Uv)) {
    Step "Downloading the uv package manager $UvVersion"
    $zip = Join-Path $Tools "uv.zip"
    Invoke-WebRequest "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip" -OutFile $zip
    Expand-Archive $zip -DestinationPath $Tools -Force
    Remove-Item $zip
}

$env:UV_PYTHON_PREFERENCE = "only-managed"   # its own Python, never one that somebody may remove or replace later
if (-not (Runs $Py)) {   # not there yet, or the app folder was moved and it still looks for the old place
    Step "Setting up a private Python 3.12"
    & $Uv venv $Venv --python 3.12 --allow-existing   # keeps the packages that are already there
    if ($LASTEXITCODE -ne 0) { throw "Could not create the Python environment." }
}

Step "Installing WildWard Listen's packages (the biggest step, a few minutes)"
& $Uv pip install --python $Py -r (Join-Path $App "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Package installation failed. Check the internet connection and run the installer again." }

Step "Checking that TensorFlow, which runs the sound model, starts on this computer"
& $Py -c "import tensorflow"
if ($LASTEXITCODE -ne 0) { throw "TensorFlow does not start (the reason is above). Most often the Microsoft Visual C++ runtime is missing. Install it from`nhttps://aka.ms/vc14/vc_redist.x64.exe`nand run the installer again." }

Step "Downloading the Perch 2.0 sound model (about 400 MB, once) so Listen works offline in the field"
Push-Location $App
& $Py -c "from listen import embed; embed._load(); print('Perch 2.0 ready')"
$ok = $LASTEXITCODE
if ($ok -ne 0) {
    Pop-Location
    throw "The sound model could not be downloaded or loaded (the reason is above). Check the internet connection and run the installer again."
}

Step "Trying it out on a test recording"
& $Py -m listen.selftest
$ok = $LASTEXITCODE
Pop-Location
if ($ok -ne 0) { throw "WildWard Listen is installed but does not work on this computer yet. The reason is above. Please send it to wildward.org@gmail.com." }

$start = "'WildWard Listen.bat' in the folder $App"
if (-not $NoShortcut) {
    Step "Adding a 'WildWard Listen' shortcut to the desktop"
    try {   # everything is installed by now, so a missing shortcut must not look like a failed setup
        if (-not $Desktop) { $Desktop = [Environment]::GetFolderPath("Desktop") }
        $file = Join-Path $Desktop "WildWard Listen.lnk"
        # WScript.Shell cannot write letters outside the code page of this Windows, as in many Vietnamese, Thai and Hungarian
        # user names. Explorer's own interface can, but it only changes a shortcut that is there. So first an empty one.
        [IO.File]::WriteAllBytes($file, ([byte[]](76,0,0,0, 1,20,2,0, 0,0,0,0, 192,0,0,0, 0,0,0,70) + [byte[]]::new(60)))
        $lnk = (New-Object -ComObject Shell.Application).NameSpace($Desktop).ParseName("WildWard Listen.lnk").GetLink
        $lnk.Path = Join-Path $Venv "Scripts\pythonw.exe"   # pythonw: opens the app window with no console
        $lnk.Arguments = "`"$(Join-Path $App 'run.py')`" --app"
        $lnk.WorkingDirectory = $App
        $lnk.Description = "Offline bat-call review"
        $lnk.SetIconLocation((Join-Path $App "listen\ui\icon.ico"), 0)
        $lnk.Save()
        $start = "'WildWard Listen' on your desktop"
    } catch {
        Write-Host "That did not work ($($_.Exception.Message)). Listen itself is ready."
        if ($file) { Remove-Item -LiteralPath $file -ErrorAction SilentlyContinue }
    }
}

Remove-Item -Recurse -Force $env:UV_CACHE_DIR -ErrorAction SilentlyContinue   # packages are installed, the downloads can go

Write-Host ""
Write-Host "Done. To start, double-click $start" -ForegroundColor Green
