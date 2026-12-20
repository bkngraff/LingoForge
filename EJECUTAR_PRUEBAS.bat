@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
title Nephelym Translator - Pruebas automaticas
cd /d "%~dp0"
py -3 --version >nul 2>&1
if errorlevel 1 (
  echo No se encontro Python 3. Instalalo desde https://www.python.org/downloads/
  pause
  exit /b 1
)
echo Ejecutando pruebas automaticas (no necesitan Ollama)...
echo.
py -3 -m unittest discover -v
echo.
if errorlevel 1 (echo HAY PRUEBAS QUE FALLARON.) else (echo TODAS LAS PRUEBAS PASARON.)
pause
