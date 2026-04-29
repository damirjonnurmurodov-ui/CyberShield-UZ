#!/bin/bash
# CyberShield UZ - Railway startup script (barcha service'lar)

echo "🚀 CyberShield UZ boshlanmoqda..."

# Trap server (background)
echo "🔴 Trap server boshlanmoqda..."
uvicorn trap_server.app:app --host 0.0.0.0 --port 8080 &
TRAP_PID=$!

# WebApp (background)
echo "🌐 WebApp boshlanmoqda..."
python webapp_server.py &
WEBAPP_PID=$!

# Bot (foreground - asosiy process)
echo "🤖 Bot boshlanmoqda..."
python -u bot.py

# Bot to'xtaganda barchasini to'xtatish
kill $TRAP_PID $WEBAPP_PID 2>/dev/null