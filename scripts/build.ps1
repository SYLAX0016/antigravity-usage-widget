$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Py = Join-Path $Root ".venv\Scripts\python.exe"
$PyInstaller = Join-Path $Root ".venv\Scripts\pyinstaller.exe"
if (-not (Test-Path $Py)) { throw "Missing .venv (Python 3.12). Create it first." }
if (-not (Test-Path $PyInstaller)) {
    & $Py -m pip install pyinstaller
    if ($LASTEXITCODE -ne 0) { throw "pip install pyinstaller failed" }
}

$Version = "1.0.1"
Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue

& $PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\antigravity_usage.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$Zip = Join-Path $Root "dist\AntigravityUsage-$Version-win64.zip"
Remove-Item $Zip -ErrorAction SilentlyContinue
Compress-Archive -Path "dist\Antigravity Usage" -DestinationPath $Zip
$Hash = (Get-FileHash $Zip -Algorithm SHA256).Hash.ToLower()
Set-Content -Path "$Zip.sha256" -Value "$Hash  $(Split-Path -Leaf $Zip)" -Encoding ascii

Write-Host "Artifact: $Zip"
Write-Host "SHA-256:  $Hash"
