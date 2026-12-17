# Start the HandoffLock competition demo with optional real-model keys.
# Keys are typed hidden, kept only in this PowerShell process, and never written to disk.
Set-Location -LiteralPath $PSScriptRoot

function Read-Key([string]$name) {
    $secure = Read-Host "Paste $name (hidden; press Enter to skip)" -AsSecureString
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr).Trim() }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

foreach ($name in @("OPENAI_API_KEY", "GEMINI_API_KEY")) {
    $value = Read-Key $name
    if ($value) { Set-Item -Path "Env:$name" -Value $value; Write-Host "$name set for this window only." }
    else { Write-Host "$name skipped." }
}
Clear-Host
Write-Host "Starting HandoffLock (competition mode). Press Ctrl+C to stop."
& .\.venv\Scripts\python.exe -m handofflock.ui.server --competition
