@echo off
setlocal
pushd "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" goto run
where uv >nul 2>nul
if errorlevel 1 (
    echo PalmStage requires uv and Python 3.12. See README.md for setup.
    pause
    exit /b 1
)
uv sync --locked --no-dev --python 3.12 || goto failed
:run
".venv\Scripts\python.exe" -m palmstage %*
if errorlevel 1 goto failed
popd
exit /b 0
:failed
echo PalmStage could not start. See the message above.
pause
popd
exit /b 1
