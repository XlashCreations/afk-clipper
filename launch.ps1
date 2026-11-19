# Opens AFK Clipper on Windows: starts the clipper hidden if it isn't running, waits for the review page,
# then opens it (Edge or Chrome app window when available, default browser otherwise). Never starts two.
# NOTE: written carefully but not tested on a real Windows PC yet.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $dir
$port = 8765
$m = Select-String -Path (Join-Path $dir 'config.toml') -Pattern '^\s*review_port\s*=\s*(\d+)' -ErrorAction SilentlyContinue | Select-Object -First 1
if ($m) { $port = [int]$m.Matches[0].Groups[1].Value }
$url = "http://localhost:$port"

function PageUp {
  try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 "http://127.0.0.1:$port/api/control" | Out-Null; return $true }
  catch { if ($_.Exception.Response) { return $true } else { return $false } }   # 401 = up, password-protected
}

if (-not (PageUp)) {
  $running = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*afkclipper run*' }
  if (-not $running) {
    $py = Join-Path $dir '.venv\Scripts\python.exe'
    if (-not (Test-Path $py)) {
      Add-Type -AssemblyName PresentationFramework
      [System.Windows.MessageBox]::Show('AFK Clipper is not installed yet. Double-click install.bat first.', 'AFK Clipper') | Out-Null
      exit 1
    }
    New-Item -ItemType Directory -Force -Path (Join-Path $dir 'clips') | Out-Null
    Start-Process -WindowStyle Hidden -FilePath $py -ArgumentList '-m', 'afkclipper', 'run' -WorkingDirectory $dir `
      -RedirectStandardOutput (Join-Path $dir 'clips\console.log') -RedirectStandardError (Join-Path $dir 'clips\console-err.log')
  }
  for ($i = 0; $i -lt 60 -and -not (PageUp); $i++) { Start-Sleep -Seconds 1 }
  if (-not (PageUp)) {
    Add-Type -AssemblyName PresentationFramework
    [System.Windows.MessageBox]::Show("AFK Clipper didn't start. See clips\afkclipper.log in $dir", 'AFK Clipper') | Out-Null
    exit 1
  }
}

$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
$chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe", "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($chrome) { Start-Process $chrome "--app=$url" }
elseif ($edge) { Start-Process $edge "--app=$url" }
else { Start-Process $url }
