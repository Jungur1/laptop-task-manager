# -*- coding: utf-8 -*-
# 노트북 작업 관리 (하이브리드 · Liquid Glass) 바탕화면 및 시작 메뉴 바로가기 생성기
# 주의: 시작프로그램(자동 시작)이나 백그라운드 서비스는 일절 등록하지 않습니다.

$ErrorActionPreference = 'Stop'
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ExePath = Join-Path $AppDir 'LaptopTaskManager.exe'
$IcoPath = Join-Path $AppDir '_internal\assets\app.ico'

if (-not (Test-Path -LiteralPath $ExePath)) {
    Write-Host "오류: LaptopTaskManager.exe를 찾을 수 없습니다: $ExePath" -ForegroundColor Red
    exit 1
}

$WshShell = New-Object -ComObject WScript.Shell

$Targets = @(
    (Join-Path ([Environment]::GetFolderPath('Desktop')) '노트북 작업 관리.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Programs')) '노트북 작업 관리.lnk')
)

foreach ($ShortcutPath in $Targets) {
    $Shortcut = $WshShell.CreateShortcut($ShortcutPath)
    $Shortcut.TargetPath = $ExePath
    $Shortcut.WorkingDirectory = $AppDir
    $Shortcut.Description = '노트북 작업 관리 (하이브리드 · Liquid Glass)'
    if (Test-Path -LiteralPath $IcoPath) {
        $Shortcut.IconLocation = "$IcoPath,0"
    } else {
        $Shortcut.IconLocation = "$ExePath,0"
    }
    $Shortcut.Save()
    Write-Host "바로가기 생성 완료: $ShortcutPath" -ForegroundColor Green
}

Write-Host ""
Write-Host "[작업 표시줄 고정 방법]" -ForegroundColor Cyan
Write-Host "1) LaptopTaskManager.exe를 실행한 뒤, 작업 표시줄에 뜬 아이콘을 우클릭 -> '작업 표시줄에 고정'"
Write-Host "2) 또는 탐색기에서 LaptopTaskManager.exe 우클릭 -> '더 많은 옵션 표시' -> '작업 표시줄에 고정'"
Write-Host "3) 또는 시작 메뉴에서 '노트북 작업 관리' 검색 -> 우클릭 -> '작업 표시줄에 고정'"
