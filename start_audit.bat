@echo off
cd /d %~dp0
if "%AUDIT_SERVICE_TOKEN%"=="" (
  echo [audit] AUDIT_SERVICE_TOKEN not set - using DEV token. Never do this outside localhost.
  set AUDIT_SERVICE_TOKEN=dev-token-change-me
)
set PYTHONPATH=%~dp0Backend;%~dp0sdk\python;%PYTHONPATH%
python -m uvicorn backend_AUDIT.main:create_app --factory --host 127.0.0.1 --port 8190
