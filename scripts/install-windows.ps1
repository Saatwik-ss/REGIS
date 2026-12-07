param(
    [string]$Repo = "Saatwik-ss/REGIS",
    [string]$InstallDir = (Join-Path $HOME "REGIS"),
    [switch]$BasicOnly
)

$ErrorActionPreference = "Stop"
$KeyFingerprint = "7F57E98F253E0D33A4FE0F9F08FEAA188258BE25899713939DD85BA9C3E2A635"

Write-Host "==> Installing REGIS OS into $InstallDir" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null

$ZipPath = Join-Path $env:TEMP "regis-bundle.zip"
Invoke-WebRequest -UseBasicParsing "https://github.com/$Repo/archive/refs/heads/main.zip" -OutFile $ZipPath
Expand-Archive -Force -Path $ZipPath -DestinationPath $InstallDir
Remove-Item -Force -ErrorAction SilentlyContinue $ZipPath

$Launcher = Get-ChildItem -Path $InstallDir -Filter "Start-REGIS.cmd" -Recurse | Select-Object -First 1
if (-not $Launcher) {
    throw "Start-REGIS.cmd not found after extracting repository archive."
}
$RegisRoot = $Launcher.DirectoryName
$DistDir = Join-Path $RegisRoot "dist"
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

# Download and verify signing public key
$PubKeyPath = Join-Path $DistDir "regis-public.pem"
Invoke-WebRequest -UseBasicParsing "https://raw.githubusercontent.com/$Repo/main/docs/regis-public.pem" -OutFile $PubKeyPath
$ActualHash = (Get-FileHash -Path $PubKeyPath -Algorithm SHA256).Hash.ToUpperInvariant()
if ($ActualHash -ne $KeyFingerprint) {
    Remove-Item -Force -ErrorAction SilentlyContinue $PubKeyPath
    throw "Public key fingerprint mismatch: expected $KeyFingerprint, got $ActualHash"
}

# Download OS archive (default AI-Native OS includes bundled Offline Qwen3 0.6B)
$PackageName = if ($BasicOnly) { "regis-linux-basic" } else { "regis-linux-ai" }
$ArchivePath = Join-Path $DistDir "$PackageName.tar.gz"
$SigPath = Join-Path $DistDir "$PackageName.tar.gz.sig"
Write-Host "==> Downloading $PackageName.tar.gz and RSA signature..." -ForegroundColor Cyan
Invoke-WebRequest -UseBasicParsing "https://github.com/$Repo/releases/latest/download/$PackageName.tar.gz" -OutFile $ArchivePath
Invoke-WebRequest -UseBasicParsing "https://github.com/$Repo/releases/latest/download/$PackageName.tar.gz.sig" -OutFile $SigPath

if (Get-Command openssl -ErrorAction SilentlyContinue) {
    & openssl dgst -sha256 -verify $PubKeyPath -signature $SigPath $ArchivePath
    if ($LASTEXITCODE -ne 0) { throw "Signature verification failed for $PackageName.tar.gz" }
}

# Default install also downloads Ollama + qwen3:4b alongside Offline Qwen3 0.6B
if (-not $BasicOnly) {
    $OllamaExe = Get-Command ollama -ErrorAction SilentlyContinue
    if (-not $OllamaExe) {
        $Candidate = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
        if (-not (Test-Path $Candidate) -and (Get-Command winget -ErrorAction SilentlyContinue)) {
            Write-Host "==> Installing Ollama for local Qwen3 4B inference..." -ForegroundColor Cyan
            winget install --id Ollama.Ollama -e --accept-source-agreements --accept-package-agreements
        }
        if (Test-Path $Candidate) {
            $env:Path = (Split-Path $Candidate) + ";" + $env:Path
        }
    }
    if (Get-Command ollama -ErrorAction SilentlyContinue) {
        try {
            Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 | Out-Null
        } catch {
            Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
            for ($i = 0; $i -lt 20; $i++) {
                Start-Sleep -Milliseconds 500
                try { Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 1 | Out-Null; break } catch {}
            }
        }
        Write-Host "==> Downloading qwen3:4b into local Ollama..." -ForegroundColor Cyan
        & ollama pull qwen3:4b
        if ($LASTEXITCODE -ne 0) { throw "Failed to pull qwen3:4b via Ollama." }
    } else {
        Write-Warning "Ollama could not be installed automatically. Install Ollama and run: ollama pull qwen3:4b"
    }
}

Write-Host ""
Write-Host "REGIS setup complete in: $RegisRoot" -ForegroundColor Green
Write-Host "Run `"$($Launcher.FullName)`" (or pass --pull-models / --no-ollama) to launch REGIS."
