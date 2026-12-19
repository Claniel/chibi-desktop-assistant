# Инсталира асистента в папката, в която е разархивиран (пуска се с двоен клик на Install.cmd; в пакета за приятел – «Инсталирай.cmd»).
# Сваля: Python (чрез uv), пакетите, моделите и llama.cpp. Проверява подписа (sha256) на всичко свалено.
# Може да се пуска пак: прескача готовото и довършва липсващото.
param(
    [string]$ModelsFrom = "",     # папка с готови модели (напр. от флашка) – вместо да се свалят
    [string]$BinFrom = "",        # папка с готовите архиви на llama.cpp – вместо да се свалят
    [string[]]$ShortcutDirs = @(), # къде да са иконките (по подразбиране: работния плот и менюто Старт)
    [switch]$NoLaunch,            # не я пуска накрая (за проверки)
    [switch]$NoPause              # не чака Enter накрая (за проверки)
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Log = Join-Path $Root "install.log"
$Cmd = if (Test-Path -LiteralPath (Join-Path $Root "Install.cmd")) { "Install.cmd" } else { "Инсталирай.cmd" }
try { Start-Transcript -Path $Log -Append | Out-Null } catch {}

# --- какво се сваля (версии и подписи са заковани) ---
$UvVersion = "0.13.10"
$UvUrl = "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip"
$UvSha = "297b3881fe1adfb922becc2c1613202abb41dc83ea5ff43d472aa087ca1f8683"
$PyVersion = "3.12.10"
$Llama = "b13361"
$LlamaBase = "https://github.com/ggml-org/llama.cpp/releases/download/$Llama"
$LlamaVulkan = @{ name = "llama-$Llama-bin-win-vulkan-x64.zip"; sha = "987b5fc2058fdbefac6cd17eeafb3cc64304ecb3a9a829ea9f1f3b88ed7467e4" }
# (cudart първо: щом llama-server.exe е на място, и двата архива са разопаковани)
# CUDA 13.5 иска драйвер NVIDIA 580 или по-нов; за по-стар драйвер – CUDA 12.4
$LlamaCuda = @{
    "13.5" = @(
        @{ name = "cudart-llama-bin-win-cuda-13.5-x64.zip"; sha = "c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba" },
        @{ name = "llama-$Llama-bin-win-cuda-13.5-x64.zip"; sha = "b91b1bb56b675294fa7968fc2e9ba8fec43135a02ae3b4556b0c75cb0d17ddb9" })
    "12.4" = @(
        @{ name = "cudart-llama-bin-win-cuda-12.4-x64.zip"; sha = "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6" },
        @{ name = "llama-$Llama-bin-win-cuda-12.4-x64.zip"; sha = "2e7c914a805d3230218f4eafb3cbadb3d62e185f06378931d0ba040c6fbd7b44" })
}

function Get-NvidiaDriver($card) {
    # «32.0.16.2140» → 621.40 (последните пет цифри са версията на драйвера)
    $digits = ($card.DriverVersion -split "\.")[-2..-1] -join ""
    if ($digits.Length -lt 5) { return 0 }
    $v = $digits.Substring($digits.Length - 5)
    return [double]("{0}.{1}" -f $v.Substring(0, 3), $v.Substring(3))
}

function Say([string]$text, [string]$color = "Gray") { Write-Host $text -ForegroundColor $color }
function Step([string]$text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }

function Get-Sha([string]$path) { (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant() }

function Get-Verified([string]$url, [string]$dest, [string]$sha, [string]$localDir = "") {
    # сваля (или взима от $localDir) и проверява подписа; грешен подпис = файлът се трие и всичко спира
    if (Test-Path -LiteralPath $dest) {
        if ((Get-Sha $dest) -eq $sha) { return }
        Remove-Item -LiteralPath $dest -Force
    }
    $name = Split-Path -Leaf $dest
    $part = "$dest.part"
    Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue
    $local = if ($localDir) { Join-Path $localDir $name } else { "" }
    if ($local -and (Test-Path -LiteralPath $local)) {
        Say "  копирам $name"
        Copy-Item -LiteralPath $local -Destination $part -Force
    } else {
        Say "  свалям $name"
        & curl.exe -L --fail --retry 5 --retry-delay 3 -o $part $url
        if ($LASTEXITCODE -ne 0) { throw "Не успях да сваля $name (има ли интернет?)" }
    }
    if ((Get-Sha $part) -ne $sha) {
        Remove-Item -LiteralPath $part -Force
        throw "Грешен подпис на $name – файлът е изтрит. Пусни инсталацията пак."
    }
    Move-Item -LiteralPath $part -Destination $dest -Force
    Say "  подписът е наред" "DarkGreen"
}

function Expand-To([string]$zip, [string]$dir) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    Expand-Archive -LiteralPath $zip -DestinationPath $dir -Force
}

$name = "Помощника"
try {
    $settings = Get-Content -Raw -Encoding UTF8 (Join-Path $Root "data\settings.json") | ConvertFrom-Json
    $profilePath = Join-Path $Root ("art\" + $settings.character + "\character.json")
    $name = (Get-Content -Raw -Encoding UTF8 $profilePath | ConvertFrom-Json).name
} catch {
    # без настройки (пуснато направо от хранилището) – първият герой с профил в art\
    $first = Get-ChildItem -Path (Join-Path $Root "art\*\character.json") -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($first) { try { $name = (Get-Content -Raw -Encoding UTF8 $first.FullName | ConvertFrom-Json).name } catch {} }
}

try {
    Say ""
    Say "  Инсталирам $name. Отнема 15–60 минути (сваля около 12 GB). Може да ползваш компютъра междувременно." "Yellow"

    # --- пуснато направо от архива (без разархивиране)? ---
    if ($Root -like "$env:TEMP*" -or $Root -match '\.zip') {
        throw "Първо разархивирай архива (десен бутон → Extract All / Извлечи всички) и пусни $Cmd от новата папка."
    }
    # файловете от интернет са «блокирани» от Windows – махаме знака, за да тръгват без въпроси
    Get-ChildItem -LiteralPath $Root -Recurse -File -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue

    $drive = (Get-Item -LiteralPath $Root).PSDrive
    $freeGb = [math]::Floor($drive.Free / 1GB)
    if ($freeGb -lt 16) {
        throw "На диск $($drive.Name): има само $freeGb GB свободни, а трябват около 16 GB. Освободи място или премести папката на друг диск."
    }

    # --- 1. uv (той прави Python средата) ---
    Step "1/6 Подготовка"
    $uvDir = Join-Path $Root "tools\uv"
    $uv = Join-Path $uvDir "uv.exe"
    if (-not (Test-Path -LiteralPath $uv)) {
        New-Item -ItemType Directory -Force -Path $uvDir | Out-Null
        $zip = Join-Path $uvDir "uv.zip"
        Get-Verified $UvUrl $zip $UvSha $BinFrom
        Expand-To $zip $uvDir
        Remove-Item -LiteralPath $zip -Force
    }
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $Root "python"
    $env:UV_CACHE_DIR = Join-Path $Root ".uv-cache"
    $env:UV_NO_CONFIG = "1"
    $env:UV_PYTHON_PREFERENCE = "only-managed"
    $env:UV_PYTHON_INSTALL_BIN = "0"
    $env:UV_PYTHON_INSTALL_REGISTRY = "0"

    # --- 2. Python и пакетите ---
    Step "2/6 Python и пакетите (около 1.5 GB)"
    $py = Join-Path $Root ".venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $py)) {
        # само в тази папка: без python.exe в ~\.local\bin и без запис в регистъра на Windows
        & $uv python install $PyVersion --no-bin --no-registry
        if ($LASTEXITCODE -ne 0) { throw "Python не се инсталира." }
        & $uv venv (Join-Path $Root ".venv") --python $PyVersion
        if ($LASTEXITCODE -ne 0) { throw "Python средата не се направи." }
    }
    & $uv pip install --python $py -r (Join-Path $Root "requirements.lock")
    if ($LASTEXITCODE -ne 0) { throw "Пакетите не се инсталираха." }

    # --- 3. моделите ---
    Step "3/6 Моделите – мозък, глас, слух (около 10 GB, това е най-дългото)"
    $env:PYTHONUTF8 = "1"
    $fetch = @((Join-Path $Root "tools\fetch_models.py"))
    if ($ModelsFrom) { $fetch += @("--from", $ModelsFrom) }
    & $py @fetch
    if ($LASTEXITCODE -ne 0) { throw "Някой модел не се свали или е с грешен подпис. Пусни инсталацията пак – ще продължи оттам." }

    # --- 4. llama.cpp (двигателят на мозъка) ---
    Step "4/6 Двигателят на мозъка (llama.cpp)"
    $bin = Join-Path $Root "bin"
    $dl = Join-Path $bin "_downloads"
    New-Item -ItemType Directory -Force -Path $dl | Out-Null
    if (-not (Test-Path -LiteralPath (Join-Path $bin "llama\llama-server.exe"))) {
        $f = $LlamaVulkan
        Get-Verified "$LlamaBase/$($f.name)" (Join-Path $dl $f.name) $f.sha $BinFrom
        Expand-To (Join-Path $dl $f.name) (Join-Path $bin "llama")
    }
    $nvidia = @(Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | Where-Object { $_.Name -match "NVIDIA" })
    if ($nvidia.Count -gt 0) {
        $drv = Get-NvidiaDriver $nvidia[0]
        $cudaV = if ($drv -ge 580) { "13.5" } else { "12.4" }
        Say "  видеокарта: $($nvidia[0].Name), драйвер $drv → CUDA $cudaV"
        if (-not (Test-Path -LiteralPath (Join-Path $bin "llama-cuda\llama-server.exe"))) {
            foreach ($f in $LlamaCuda[$cudaV]) {
                Get-Verified "$LlamaBase/$($f.name)" (Join-Path $dl $f.name) $f.sha $BinFrom
                Expand-To (Join-Path $dl $f.name) (Join-Path $bin "llama-cuda")
            }
        }
    } else {
        Say "  няма видеокарта NVIDIA – ползвам Vulkan (работи и с AMD/Intel, малко по-бавно)."
    }
    Remove-Item -LiteralPath $dl -Recurse -Force -ErrorAction SilentlyContinue

    # --- 5. иконки ---
    Step "5/6 Иконка на работния плот"
    $pyw = Join-Path $Root ".venv\Scripts\pythonw.exe"
    $icon = Get-ChildItem -LiteralPath (Join-Path $Root "art") -Recurse -Filter "icon.ico" -ErrorAction SilentlyContinue | Select-Object -First 1
    $iconPath = if ($icon) { $icon.FullName } else { "" }
    Add-Type -Path (Join-Path $PSScriptRoot "shortcut.cs")
    $places = if ($ShortcutDirs.Count) { $ShortcutDirs } else { @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs")) }
    foreach ($dir in $places) {
        [Assistant.Shortcut]::Make((Join-Path $dir "$name.lnk"), $pyw, "-m pixie", $Root, "$name – гласов помощник", $iconPath)
    }
    Say "  «$name» е на работния плот и в менюто Старт."

    # --- 6. последни проверки ---
    Step "6/6 Проверка"
    Remove-Item -LiteralPath $env:UV_CACHE_DIR -Recurse -Force -ErrorAction SilentlyContinue
    & $py -c "import pixie.config, pixie.app; print('  кодът тръгва')"
    if ($LASTEXITCODE -ne 0) { throw "Кодът не тръгва – виж install.log." }
    $mic = "HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    $micOff = $false
    foreach ($k in @($mic, "$mic\NonPackaged")) {
        try { if ((Get-ItemProperty -Path $k -Name Value -ErrorAction Stop).Value -eq "Deny") { $micOff = $true } } catch {}
    }
    if ($micOff) {
        Say "  Микрофонът е забранен за програмите в настройките на Windows. Отварям ги – включи" "Yellow"
        Say "  «Microphone access» и «Let desktop apps access your microphone»." "Yellow"
        Start-Process "ms-settings:privacy-microphone"
    }

    Say ""
    Say "  Готово! $name живее в тази папка – не я трий и не я местѝ." "Green"
    Say "  Пускаш я от иконката «$name» на работния плот. Повикай я по име и ѝ кажи какво да направи." "Green"
    if (-not $NoLaunch) { Start-Process -FilePath $pyw -ArgumentList "-m", "pixie" -WorkingDirectory $Root }
    $code = 0
} catch {
    Say ""
    Say "  Нещо се обърка: $($_.Exception.Message)" "Red"
    Say "  Пусни $Cmd пак – продължава оттам, докъдето е стигнала." "Red"
    Say "  Ако не помогне, прати файла install.log от тази папка." "Red"
    $code = 1
}
try { Stop-Transcript | Out-Null } catch {}
if (-not $NoPause) { Write-Host ""; Read-Host "Натисни Enter, за да затвориш този прозорец" | Out-Null }
exit $code
