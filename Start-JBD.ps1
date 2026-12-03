param([switch]$Web)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$requirements = Join-Path $PSScriptRoot 'requirements.txt'
$app = Join-Path $PSScriptRoot $(if ($Web) { 'web.py' } else { 'app.py' })

try {
    if (-not (Test-Path -LiteralPath $venvPython)) {
        if (Get-Command py.exe -ErrorAction SilentlyContinue) {
            $launcher = 'py.exe'
            $pythonFlags = @('-3')
        } elseif (Get-Command python.exe -ErrorAction SilentlyContinue) {
            $launcher = 'python.exe'
            $pythonFlags = @()
        } else {
            throw 'Install Python 3.11 or newer with Tcl/Tk from python.org.'
        }
        & $launcher @pythonFlags -c 'import sys, tkinter; raise SystemExit(sys.version_info < (3, 11))'
        if ($LASTEXITCODE -ne 0) { throw 'Python 3.11 or newer with Tcl/Tk is required.' }
        & $launcher @pythonFlags -m venv (Join-Path $PSScriptRoot '.venv')
        if ($LASTEXITCODE -ne 0) { throw 'Could not create .venv.' }
    }
    & $venvPython -c 'import importlib.metadata as m; v=m.version("bleak").split("."); raise SystemExit(v[0] != "3" or int(v[1]) < 1)' 2>$null
    if ($LASTEXITCODE -ne 0) {
        & $venvPython -m pip install --disable-pip-version-check -r $requirements
        if ($LASTEXITCODE -ne 0) { throw 'Could not install BLE dependencies.' }
    }
    if ($Web) { & $venvPython $app --open } else { & $venvPython $app }
    exit $LASTEXITCODE
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
