@echo off
rem Installs the VFG engine's Python environment in %LOCALAPPDATA%\Zapp\vfg-venv (about 4 GB):
rem PyTorch CUDA, NVIDIA's nvidia-vfx (proprietary NVIDIA licence) and PyAV (FFmpeg).
rem Needs Python 3.11 (winget install Python.Python.3.11) and an NVIDIA RTX GPU.
setlocal
set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
set "VENV=%LOCALAPPDATA%\Zapp\vfg-venv"
if not exist "%PY%" (
  echo Python 3.11 introuvable : winget install --id Python.Python.3.11 -e --scope user
  exit /b 1
)
if not exist "%VENV%\Scripts\python.exe" "%PY%" -m venv "%VENV%" || exit /b 1
"%VENV%\Scripts\python.exe" -m pip install --upgrade pip || exit /b 1
"%VENV%\Scripts\python.exe" -m pip install torch --index-url https://download.pytorch.org/whl/cu128 || exit /b 1
"%VENV%\Scripts\python.exe" -m pip install nvidia-vfx av numpy || exit /b 1
echo VFG : environnement pret dans %VENV%
