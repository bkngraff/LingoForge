@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
title Nephelym Translator
cd /d "%~dp0"
py -3 --version >nul 2>&1
if errorlevel 1 (
  echo No se encontro Python 3.
  echo Instala Python desde https://www.python.org/downloads/
  echo Durante la instalacion, habilita el Python Launcher si aparece esa opcion.
  echo Despues volve a ejecutar este archivo.
  pause
  exit /b 1
)
py -3 "%~dp0nephelym_translator.py"
if errorlevel 1 (
  echo.
  echo El programa termino con un error. Copia el mensaje para revisarlo.
  pause
)
