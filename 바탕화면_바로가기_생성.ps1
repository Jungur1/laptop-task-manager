# 바탕화면에 '노트북 작업 관리 (하이브리드)' 바로가기만 생성한다. (자동 시작·작업 스케줄러 등록 없음)
$ErrorActionPreference = 'Stop'
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Target = Join-Path $AppDir '실행.vbs'
$Desktop = [Environment]::GetFolderPath('Desktop')
$ShortcutPath = Join-Path $Desktop '노트북 작업 관리.lnk'

$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = 'wscript.exe'
$Shortcut.Arguments = '"' + $Target + '"'
$Shortcut.WorkingDirectory = $AppDir
$Shortcut.Description = '노트북 작업 관리 앱 (하이브리드 · 수동 실행 전용)'
$Shortcut.Save()

Write-Host "바탕화면 바로가기 생성 완료: $ShortcutPath"
