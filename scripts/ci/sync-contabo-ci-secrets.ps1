#!/usr/bin/env pwsh
# Stamp Contabo CI secrets onto every valuesRepo enrolled in am-gitops catalog.
# SoT for Argo token: ~/.asrax/credentials.d/argocd-prod.env (or -ArgocdEnvFile).
# Optional GitHub PAT for Contabo Approve pin dispatch (set-image-tag on am-gitops).
# Prefer a dedicated bot account (e.g. modern-portfolio) — human PATs share a 5k/hr
# quota and fail Contabo Approve under burst (HTTP 403 rate limit).
# Env precedence: AM_GITHUB_BOT_PAT, then AM_GITHUB_PAT, GITHUB_PAT, GH_TOKEN, GITHUB_TOKEN.
# Stored in GitHub as AM_GITHUB_PAT (names starting with GITHUB_ are reserved).
#
# Usage:
#   powershell -File scripts/ci/sync-contabo-ci-secrets.ps1
#   powershell -File scripts/ci/sync-contabo-ci-secrets.ps1 -DryRun
#   powershell -File scripts/ci/sync-contabo-ci-secrets.ps1 -AlsoOrg -OrgVisibility private
#   $env:AM_GITHUB_BOT_PAT = '<bot classic PAT>'; .\scripts\ci\rotate-am-github-pat.ps1
#
# Never prints secret values. Requires: gh auth with repo admin on targets (+ admin:org for -AlsoOrg).

[CmdletBinding()]
param(
  [string]$GitopsDir = "",
  [string]$ArgocdEnvFile = "",
  [string]$Org = "AM-Portfolio",
  [switch]$AlsoOrg = $true,
  [switch]$SkipOrg,
  [ValidateSet("all", "private", "selected")]
  [string]$OrgVisibility = "all",
  [switch]$SkipGithubPat,
  # Refuse known human logins for AM_GITHUB_PAT (default). Pass -AllowHumanPat only for break-glass.
  [switch]$AllowHumanPat,
  [string[]]$HumanPatDenyList = @("ssd2658"),
  [string[]]$PreferredBotLogins = @("modern-portfolio"),
  [switch]$DryRun
)

$ErrorActionPreference = "Stop"

function Resolve-GitopsDir {
  if ($GitopsDir -and (Test-Path $GitopsDir)) { return (Resolve-Path $GitopsDir).Path }
  if ($env:AM_GITOPS_DIR -and (Test-Path $env:AM_GITOPS_DIR)) { return (Resolve-Path $env:AM_GITOPS_DIR).Path }
  $candidates = @(
    (Join-Path (Get-Location) "am-gitops"),
    "f:/am-repos/am-repos/am-gitops",
    (Join-Path $PSScriptRoot "../../../am-gitops")
  )
  foreach ($c in $candidates) {
    if (Test-Path (Join-Path $c "catalog/services.yaml")) { return (Resolve-Path $c).Path }
  }
  throw "am-gitops not found. Pass -GitopsDir or set AM_GITOPS_DIR."
}

function Load-DotEnv([string]$path) {
  $map = @{}
  Get-Content $path | ForEach-Object {
    $line = $_.Trim()
    if (-not $line -or $line.StartsWith("#")) { return }
    $i = $line.IndexOf("=")
    if ($i -lt 1) { return }
    $k = $line.Substring(0, $i).Trim()
    $v = $line.Substring($i + 1).Trim().Trim('"').Trim("'")
    $map[$k] = $v
  }
  return $map
}

function Get-EnrolledRepos([string]$gitops) {
  $catalog = Join-Path $gitops "catalog/services.yaml"
  $repos = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
  [void]$repos.Add("$Org/am-pipelines")
  [void]$repos.Add("$Org/am-gitops")
  Get-Content $catalog | ForEach-Object {
    if ($_ -match 'valuesRepo:\s*https://github.com/([^/]+)/([^/.]+)') {
      [void]$repos.Add("$($Matches[1])/$($Matches[2])")
    }
  }
  return @($repos | Sort-Object)
}

function Set-RepoSecret([string]$repo, [string]$name, [string]$value) {
  $value = $value.Trim().Trim("`r").Trim("`n")
  if ($name -eq "ARGOCD_SERVER" -and $value -notmatch '^https://[A-Za-z0-9._-]+$') {
    throw "Refusing to set ARGOCD_SERVER on $repo - expected https host URL, got len=$($value.Length)"
  }
  if ($DryRun) {
    Write-Host "DRYRUN gh secret set $name -R $repo (len=$($value.Length))"
    return
  }
  gh secret set $name -R $repo --body $value
  if ($LASTEXITCODE -ne 0) { throw "gh secret set $name -R $repo failed (exit $LASTEXITCODE)" }
  Write-Host "OK $repo :: $name (len=$($value.Length))"
}

function Set-OrgSecret([string]$name, [string]$value) {
  $value = $value.Trim().Trim("`r").Trim("`n")
  if ($DryRun) {
    Write-Host "DRYRUN gh secret set $name --org $Org --visibility $OrgVisibility (len=$($value.Length))"
    return
  }
  gh secret set $name --org $Org --visibility $OrgVisibility --body $value
  if ($LASTEXITCODE -ne 0) { throw "gh secret set $name --org $Org failed (exit $LASTEXITCODE)" }
  Write-Host "OK org/$Org :: $name (visibility=$OrgVisibility)"
}

$gitops = Resolve-GitopsDir
if (-not $ArgocdEnvFile) {
  $ArgocdEnvFile = Join-Path $env:USERPROFILE ".asrax/credentials.d/argocd-prod.env"
}
if (-not (Test-Path $ArgocdEnvFile)) {
  throw "Missing $ArgocdEnvFile - create Contabo github-ci token env first."
}
$argo = Load-DotEnv $ArgocdEnvFile
$token = $argo["ARGOCD_AUTH_TOKEN"]
$server = $argo["ARGOCD_SERVER"]
if (-not $token -or -not $server) {
  throw "ARGOCD_AUTH_TOKEN / ARGOCD_SERVER required in $ArgocdEnvFile"
}
if ($server -notmatch '^https://') { throw "ARGOCD_SERVER must be https URL (got unexpected value)" }

function Resolve-GithubPatLogin([string]$pat) {
  $headers = @{
    Authorization = "Bearer $pat"
    "User-Agent"  = "am-pipelines-sync-contabo-ci-secrets"
    Accept        = "application/vnd.github+json"
  }
  $u = Invoke-RestMethod -Uri "https://api.github.com/user" -Headers $headers
  return [string]$u.login
}

$ghPat = $null
$ghPatSource = $null
if (-not $SkipGithubPat) {
  foreach ($k in @("AM_GITHUB_BOT_PAT", "AM_GITHUB_PAT", "GITHUB_PAT", "GH_TOKEN", "GITHUB_TOKEN")) {
    $v = [Environment]::GetEnvironmentVariable($k)
    if ($v -and $v.Length -gt 20) {
      $ghPat = $v
      $ghPatSource = $k
      break
    }
  }
  if ($ghPat) {
    $login = Resolve-GithubPatLogin $ghPat
    Write-Host "AM_GITHUB_PAT candidate from $ghPatSource login=$login"
    if (-not $AllowHumanPat -and ($HumanPatDenyList -contains $login)) {
      throw @"
Refusing to stamp AM_GITHUB_PAT for human login '$login' (rate-limit hotspot for Contabo Approve).
Mint a classic PAT as bot '$($PreferredBotLogins -join "'/'")' with repo+workflow on am-gitops,
set env AM_GITHUB_BOT_PAT, then re-run scripts/ci/rotate-am-github-pat.ps1 (or this script).
Break-glass only: pass -AllowHumanPat.
"@
    }
    if ($PreferredBotLogins.Count -gt 0 -and -not ($PreferredBotLogins -contains $login)) {
      Write-Warning "PAT login '$login' is not in preferred bots ($($PreferredBotLogins -join ', ')). Stamping anyway."
    }
  }
}

$repos = Get-EnrolledRepos $gitops
Write-Host "Enrolled repos: $($repos.Count)  gitops=$gitops"
Write-Host "Argo token account=$($argo['ARGOCD_TOKEN_ACCOUNT']) expires=$($argo['ARGOCD_TOKEN_EXPIRES_APPROX'])"

if ($AlsoOrg -and -not $SkipOrg) {
  try {
    Set-OrgSecret "ARGOCD_AUTH_TOKEN" $token
    Set-OrgSecret "ARGOCD_SERVER" $server
    if ($ghPat) { Set-OrgSecret "AM_GITHUB_PAT" $ghPat }
  } catch {
    Write-Warning "Org secrets skipped (need admin:org): $($_.Exception.Message)"
  }
}

foreach ($repo in $repos) {
  try {
    Set-RepoSecret $repo "ARGOCD_AUTH_TOKEN" $token
    Set-RepoSecret $repo "ARGOCD_SERVER" $server
    # GitHub forbids secret names starting with GITHUB_ ΓÇö use AM_GITHUB_PAT in workflows.
    if ($ghPat) { Set-RepoSecret $repo "AM_GITHUB_PAT" $ghPat }
  } catch {
    Write-Warning "SKIP $repo : $($_.Exception.Message)"
  }
  # Do NOT stamp ARGOCD_* onto GitHub Environments. Env secrets override repo/org and
  # drift (stale preprod token ΓåÆ HTTP 401 "token is expired" while Auto sync still works).
  # Contabo Approve uses job.environment for gates only; ARGOCD_* should come from org/repo.
  foreach ($envName in @("dev", "preprod", "prod", "dr", "dig")) {
    foreach ($secretName in @("ARGOCD_AUTH_TOKEN", "ARGOCD_SERVER")) {
      try {
        if ($DryRun) {
          Write-Host "DRYRUN gh secret delete $secretName -R $repo --env $envName"
          continue
        }
        gh secret delete $secretName -R $repo --env $envName 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) {
          Write-Host "DEL $repo env/$envName :: $secretName"
        }
      } catch {
        # 404 = already absent
      }
    }
  }
}

Write-Host "Done. Contabo ARGOCD_* is org+repo only (env overrides removed to prevent token drift)."
