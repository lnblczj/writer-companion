@echo off
chcp 65001 >nul
cd /d "%~dp0"
where pyw.exe >nul 2>nul
if errorlevel 1 goto try_pythonw
start "" pyw.exe -3 "%~dp0companion.py" %*
exit /b 0
:try_pythonw
where pythonw.exe >nul 2>nul
if errorlevel 1 goto try_py
start "" pythonw.exe "%~dp0companion.py" %*
exit /b 0
:try_py
where py.exe >nul 2>nul
if errorlevel 1 goto try_python
py.exe -3 "%~dp0companion.py" %*
exit /b %errorlevel%
:try_python
where python.exe >nul 2>nul
if errorlevel 1 goto missing
python.exe "%~dp0companion.py" %*
exit /b %errorlevel%
:missing
echo 请安装 Python 3.10 或更新版本，并包含 Tkinter。
echo 安装后重新打开终端，或把 Python 加入 PATH。
pause
exit /b 1
