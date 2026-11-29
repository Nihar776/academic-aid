@echo off
REM DBATU Watcher Windows Runner
REM Can be scheduled in Windows Task Scheduler

cd /d "%~dp0"

REM If using virtualenv:
REM call venv\Scripts\activate.bat

python watcher.py %*
