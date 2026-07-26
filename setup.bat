@echo off

python setup.py build_ext --inplace
if errorlevel 1 exit /b 1

rmdir /s /q build 2>nul
del SmartRequests\session.c 2>nul
del SmartRequests\__core.c 2>nul
