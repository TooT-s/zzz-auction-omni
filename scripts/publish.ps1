# 一键发布：把本地仓库推到 GitHub
#
# 为什么需要这个脚本：本机 schannel 做证书吊销检查时连不上 OCSP/CRL，报
#   CRYPT_E_REVOCATION_OFFLINE (0x80092013)，
# 表现为 curl/git 的 "unexpected EOF" 或 "Recv failure: Connection was reset"/
# "Failed to connect after 21102 ms"。**看着像墙，其实是吊销检查失败**。
# 脚本做四件事：
#   1. http.schannelCheckRevoke=false（真正的根因修复，curl 侧等价 --ssl-no-revoke）；
#   2. HTTP/1.1 + 大 postBuffer，降低半开连接概率；
#   3. 最多重试 6 次，间隔 3/6/10/15/20/30 秒；
#   4. 失败时打印判据（网络重置 / 凭据 / 仓库不存在），不猜。
#
# 用法：
#   pwsh -File scripts/publish.ps1                 # 推 main
#   pwsh -File scripts/publish.ps1 -Remote origin  # 指定 remote
#
# 前置：远端空仓库必须已存在（GitHub 网页 New repository，public，不要勾
# 「Add a README」），或本机已装 gh 并 `gh auth login`。

param(
    [string]$Remote = "origin",
    [string]$Branch = "main",
    [string]$Repo = "TooT-s/zzz-auction-omni"
)

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root

$env:GIT_TERMINAL_PROMPT = "0"
git config http.version HTTP/1.1
git config http.postBuffer 524288000
git config http.schannelCheckRevoke false

$url = "https://github.com/$Repo.git"
$rp = git remote get-url $Remote 2>$null
if (-not $rp) {
    git remote add $Remote $url
    Write-Host "已添加 remote $Remote -> $url"
}

$waits = @(3, 6, 10, 15, 20, 30)
for ($i = 0; $i -lt $waits.Count; $i++) {
    Write-Host "`n[第 $($i + 1) 次] git push $Remote $Branch ..."
    $out = git push -u $Remote $Branch 2>&1
    $code = $LASTEXITCODE
    $out | Select-Object -Last 6 | ForEach-Object { Write-Host "  $_" }

    if ($code -eq 0) {
        Write-Host "`n推送成功：https://github.com/$Repo" -ForegroundColor Green
        exit 0
    }

    $text = ($out | Out-String)
    if ($text -match "could not read Username|Authentication failed|403") {
        Write-Host "`n判据：凭据问题（不是网络）。请在 GitHub 网页建好空仓库后，" -ForegroundColor Yellow
        Write-Host "1) 安装 GitHub CLI 并 gh auth login；或" -ForegroundColor Yellow
        Write-Host "2) 用有 repo 权限的 PAT：git remote set-url $Remote https://<user>:<token>@github.com/$Repo.git" -ForegroundColor Yellow
        exit 2
    }
    if ($text -match "not found|404") {
        Write-Host "`n判据：远端仓库不存在。请先在 https://github.com/new 建 public 空仓库 $Repo" -ForegroundColor Yellow
        exit 3
    }
    if ($text -match "Recv failure|Connection was reset|Could not connect|timed out|REVOCATION") {
        Write-Host "判据：网络层被重置/超时（已知现象），等待 $($waits[$i]) 秒后重试" -ForegroundColor DarkYellow
        Write-Host "      若报 CRYPT_E_REVOCATION_OFFLINE，先确认已执行 git config http.schannelCheckRevoke false" -ForegroundColor DarkYellow
    }

    if ($i -lt $waits.Count - 1) { Start-Sleep -Seconds $waits[$i] }
}

Write-Host "`n6 次都失败：网络窗口未打开。等几分钟再跑本脚本即可，本地提交不会丢。" -ForegroundColor Red
exit 1
