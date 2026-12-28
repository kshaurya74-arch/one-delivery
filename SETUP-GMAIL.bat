@echo off
cd /d "%~dp0"
python -m pip install "cryptography>=43" && python setup_gmail.py
pause
