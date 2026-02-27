Param(
  [string]$OutDir = "assets/diagrams/out",
  [int]$Width = 1200,
  [int]$Height = 900,
  [int]$Scale = 2
)

$ErrorActionPreference = "Stop"

$chrome = Join-Path $env:LocalAppData "Google\\Chrome\\Application\\chrome.exe"
if (-not (Test-Path $chrome)) {
  throw "Chrome not found at $chrome"
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

function Render-One([string]$HtmlPath, [string]$OutPng) {
  $fullHtml = (Resolve-Path $HtmlPath).Path
  $fullOut = (Resolve-Path $OutDir).Path + "\\" + $OutPng
  $url = "file:///" + ($fullHtml -replace "\\\\", "/")

  & $chrome `
    "--headless=new" `
    "--disable-gpu" `
    "--hide-scrollbars" `
    "--force-device-scale-factor=$Scale" `
    "--window-size=$Width,$Height" `
    "--screenshot=$fullOut" `
    $url | Out-Null

  if (-not (Test-Path $fullOut)) {
    throw "Failed to render $HtmlPath -> $fullOut"
  }
}

Render-One "assets/diagrams/human.svg" "human.png"
Render-One "assets/diagrams/agent.svg" "agent.png"

Write-Host "Rendered:"
Write-Host " - $OutDir\\human.png"
Write-Host " - $OutDir\\agent.png"
