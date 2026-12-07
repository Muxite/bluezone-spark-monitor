@echo off
rem The lighter option: Microsoft Edge in kiosk mode, nothing to install. Set COCKPIT_URL first, for example: set COCKPIT_URL=http://spark-host:8765
if "%COCKPIT_URL%"=="" (echo Set COCKPIT_URL to the cockpit address first. & exit /b 1)
start "" msedge --kiosk "%COCKPIT_URL%/tv" --edge-kiosk-type=fullscreen --no-first-run --disable-features=Translate --user-data-dir="%TEMP%\spark-cockpit-tv-edge"
