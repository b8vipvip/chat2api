$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot
python -m pip install --upgrade pyinstaller pillow pyautogui
python -m PyInstaller --noconfirm --clean --onefile --console `
  --name Chat2API-Dot-LocalClient `
  --version-file scripts/dot_local_client_version.txt `
  --collect-all PIL --collect-all pyautogui `
  scripts/dot_local_client.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }
.\dist\Chat2API-Dot-LocalClient.exe --help
if ($LASTEXITCODE -ne 0) { throw "Packaged client smoke test failed with exit code $LASTEXITCODE" }
Write-Host "Built dist\Chat2API-Dot-LocalClient.exe"