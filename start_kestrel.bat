@echo off
cd /d D:\ZerodhaTrading\systematic-trading
start "Kestrel server" cmd /k python -m uvicorn app:app --host 127.0.0.1 --port 8000 --reload
timeout /t 5 /nobreak >nul
start "" "http://127.0.0.1:8000"
