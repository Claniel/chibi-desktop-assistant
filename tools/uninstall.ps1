# Премахва асистента: спира го, трие иконките и цялата папка (с моделите и настройките).
param([switch]$Yes)

$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$Root = Split-Path -Parent $PSScriptRoot

$name = "Помощника"
try {
    $settings = Get-Content -Raw -Encoding UTF8 (Join-Path $Root "data\settings.json") | ConvertFrom-Json
    $name = (Get-Content -Raw -Encoding UTF8 (Join-Path $Root ("art\" + $settings.character + "\character.json")) | ConvertFrom-Json).name
} catch {
    $first = Get-ChildItem -Path (Join-Path $Root "art\*\character.json") -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($first) { try { $name = (Get-Content -Raw -Encoding UTF8 $first.FullName | ConvertFrom-Json).name } catch {} }
}

Write-Host ""
Write-Host "  Това ще изтрие $name от компютъра: програмата, моделите и настройките ѝ" -ForegroundColor Yellow
Write-Host "  (папката $Root)." -ForegroundColor Yellow
if (-not $Yes) {
    $answer = Read-Host "  Да продължа ли? Напиши да и натисни Enter"
    if ($answer -notmatch "^\s*(да|da|yes|y)\s*$") { Write-Host "  Нищо не е изтрито."; Read-Host "Enter за изход" | Out-Null; exit 0 }
}

# спира я (и мозъка ѝ), ако работи от тази папка
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($Root, [StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2

# иконките, които сочат към тази папка
Add-Type -Path (Join-Path $PSScriptRoot "shortcut.cs")
foreach ($dir in @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))) {
    Get-ChildItem -LiteralPath $dir -Filter "*.lnk" -ErrorAction SilentlyContinue | ForEach-Object {
        $target = try { [Assistant.Shortcut]::WorkDir($_.FullName) } catch { "" }
        if ($target -and $target.TrimEnd("\") -ieq $Root.TrimEnd("\")) { Remove-Item -LiteralPath $_.FullName -Force }
    }
}

Set-Location $env:TEMP
Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
if (Test-Path -LiteralPath $Root) {
    Write-Host "  Някои файлове не се изтриха (може би са отворени). Рестартирай и изтрий папката на ръка:" -ForegroundColor Red
    Write-Host "  $Root" -ForegroundColor Red
} else {
    Write-Host "  $name е премахната." -ForegroundColor Green
}
if (-not $Yes) { Read-Host "Enter за изход" | Out-Null }
