# Start the TV window when this Windows user logs in. Run once from the tv-app folder after `npm install`.
$app = $PSScriptRoot
$exe = Join-Path $app 'node_modules\electron\dist\electron.exe'
if (-not (Test-Path $exe)) { Write-Error 'Run npm install first.'; exit 1 }
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Spark cockpit TV.lnk'
$sh = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$sh.TargetPath = $exe; $sh.Arguments = '. --kiosk'; $sh.WorkingDirectory = $app; $sh.WindowStyle = 7; $sh.Save()
Write-Host "Created $lnk. Put the cockpit address in config.json (copy config.example.json) or set COCKPIT_URL for this user."
