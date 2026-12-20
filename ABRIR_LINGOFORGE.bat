@echo off
setlocal
title LingoForge
cd /d "%~dp0"
set "PREFERRED=%LocalAppData%\Programs\Python\Python314\python.exe"
if not exist "%PREFERRED%" set "PREFERRED=%USERPROFILE%\AppData\Local\Programs\Python\Python314\python.exe"
if exist "%PREFERRED%" (
  "%PREFERRED%" -B "%~dp0lingoforge_editor.py" %*
  goto finished
)
py -3 -B "%~dp0lingoforge_editor.py" %*
:finished
if errorlevel 1 (
  echo No se pudo iniciar LingoForge. Verifica Python 3 con Tkinter.
  pause
  exit /b 1
)
