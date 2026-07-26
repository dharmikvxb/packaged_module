@echo off
if "%PYPI_TOKEN%"=="" (
    echo [X] PYPI_TOKEN not set. Run: setx PYPI_TOKEN pypi-xxxxxxxxxxxx
    pause & exit /b 1
)
REM ---- Ensure publish toolchain supports modern wheel metadata ----
python -m pip install --upgrade build twine packaging
if errorlevel 1 pause & exit /b 1
REM ---- Bump version by 0.1 on every publish ----
python bump_version.py
if errorlevel 1 pause & exit /b 1
REM ---- Clean ----
rmdir /s /q dist build 2>nul
for /d %%i in (*.egg-info) do rmdir /s /q "%%i" 2>nul
REM ---- Build + Upload ----
python -m build --wheel
if errorlevel 1 pause & exit /b 1
python -m twine check dist\*.whl
if errorlevel 1 pause & exit /b 1
python -m twine upload dist\*.whl --skip-existing -u __token__ -p %PYPI_TOKEN%
if errorlevel 1 pause & exit /b 1
echo.
echo [OK] Done.
pause