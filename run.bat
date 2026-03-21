@echo off
echo Starting RBCC Golf Hub...
start "" http://localhost:5000
python -m flask run --host=0.0.0.0 --port=5000
pause
