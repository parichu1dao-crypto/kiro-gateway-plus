$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$env:KIRO_RS_BASE_URL = "http://127.0.0.1:8990"
$env:KIRO_RS_ADMIN_KEY = "change-me-admin-key"
$env:KIRO_BALANCE_HOST = "127.0.0.1"
$env:KIRO_BALANCE_PORT = "9020"
$env:KIRO_BALANCE_CACHE_FILE = "$root\balance-cache.json"
$env:KIRO_BALANCE_CACHE_TTL_SECONDS = "1800"

python .\server.py
