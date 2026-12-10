@echo off
rem Double-click to update qBitdebrid to the newest version. Keeps your .env. Written by an AI; read update.ps1 first.
rem "& exit /b" is on the same line on purpose: update.ps1 replaces this file while it runs.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update.ps1" %* & exit /b
