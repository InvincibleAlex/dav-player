@echo off
setlocal
title Player camere
cd /d "%~dp0"
set "VPY=%~dp0app\.venv\Scripts\python.exe"

"%VPY%" -c "import sys" >nul 2>&1 && goto deps

set "PY="
call :find
if not defined PY (
  echo Python lipseste. Il descarc de pe python.org si il instalez, dureaza 1-2 minute...
  rem pornit din PowerShell 7, Windows PowerShell ar mosteni module nepotrivite
  set "PSModulePath="
  powershell -NoProfile -ExecutionPolicy Bypass -File "app\install-python.ps1"
  call :find
)
if not defined PY goto nopython

echo Pregatesc playerul (doar la prima pornire)...
%PY% -m venv --clear "app\.venv"
if errorlevel 1 goto nopython

:deps
if exist "app\.venv\gata.txt" goto run
echo Instalez componenta pentru miniaturi...
"%VPY%" -m pip install --disable-pip-version-check -q -r "app\requirements.txt"
if errorlevel 1 (
  echo Nu am putut instala miniaturile. Playerul merge si fara ele; incerc din nou la urmatoarea pornire.
) else (
  echo ok> "app\.venv\gata.txt"
)

:run
"%VPY%" "app\server.py" %*
if errorlevel 1 (
  echo.
  echo Playerul s-a oprit cu o eroare. Mesajul este mai sus.
  pause
)
exit /b

:find
call :try py -3
if defined PY exit /b
call :try python
if defined PY exit /b
call :try "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
exit /b

:try
%* -c "import sys, venv, tkinter; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 set PY=%*
exit /b

:nopython
echo.
echo Nu am putut pregati Python. Instaleaza-l de la https://www.python.org/downloads/ si porneste din nou.
pause
exit /b 1
