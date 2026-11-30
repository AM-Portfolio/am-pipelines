#!/usr/bin/env pwsh
# Rotate org + enrolled-repo AM_GITHUB_PAT to a dedicated bot account.
# Contabo Approve dispatches set-image-tag via this PAT; human PATs (e.g. ssd2658)
# share a 5k/hr quota and fail under burst.
#
# Prerequisites:
#   1. Org member bot account (preferred: modern-portfolio)
#   2. Classic PAT for that bot: repo + workflow (dispatch set-image-tag on am-gitops)
#   3. Set env AM_GITHUB_BOT_PAT (or pass -Pat)
#
# Usage:
#   $env:AM_GITHUB_BOT_PAT = 'ghp_...'
#   powershell -File scripts/ci/rotate-am-github-pat.ps1
#   powershell -File scripts/ci/rotate-am-github-pat.ps1 -Pat $env:AM_GITHUB_BOT_PAT -DryRun

[CmdletBinding()]
param(
  [string]$Pat = "",
  [string]$GitopsDir = "",
  [string]$Org = "AM-Portfolio",
  [string[]]$PreferredBotLogins = @("modern-portfolio"),
  [string[]]$HumanPatDenyList = @("ssd2658"),
  [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if (-not $Pat) {
  foreach ($k in @("AM_GITHUB_BOT_PAT", "AM_GITHUB_PAT")) {
    $v = [Environment]::GetEnvironmentVariable($k)
    if ($v -and $v.Length -gt 20) { $Pat = $v; break }
  }
}
if (-not $Pat) {
  throw "Set AM_GITHUB_BOT_PAT (bot classic PAT) or pass -Pat. Preferred bot: $($PreferredBotLogins -join ', ')."
}

$env:AM_GITHUB_BOT_PAT = $Pat

$sync = Join-Path $PSScriptRoot "sync-contabo-ci-secrets.ps1"
$syncParams = @{
  AlsoOrg            = $true
  OrgVisibility      = "all"
  PreferredBotLogins = $PreferredBotLogins
  HumanPatDenyList   = $HumanPatDenyList
}
if ($GitopsDir) { $syncParams.GitopsDir = $GitopsDir }
if ($DryRun) { $syncParams.DryRun = $true }

Write-Host "Rotating AM_GITHUB_PAT via sync-contabo-ci-secrets.ps1 (bot-prefer, human-deny)..."
& $sync @syncParams
Write-Host "Done. Contabo Approve will use the new AM_GITHUB_PAT on next run."
