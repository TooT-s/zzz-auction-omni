# 用 curl + tar 抓六个仓库的最新源码。
#
# 为什么不用 git / python urllib：
#   * git 通道到 github.com 被间歇性重置（Recv failure），即便关掉吊销检查也一样；
#   * python urllib 的 read 会长时间阻塞，重试逻辑迟迟不触发（实测卡 6 分钟以上）；
#   * curl 有 --max-time / --connect-timeout，超时可靠，且 api.github.com 与
#     codeload.github.com 在本机可达（配合 --ssl-no-revoke 绕开 schannel 吊销离线）。
param(
    [string]$Dest = 'C:\Users\20484\WorkBuddy\2026-12-28-upstream',
    [string]$Token = $env:GH_TOKEN,
    [string[]]$Only = @()
)

$ErrorActionPreference = 'Continue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$repos = @(
    'LS-plan/zzz-auction-afk',
    'LLsetnow/ZenlessZoneZero-Auction-Advisor',
    'sr420r/auction-tycoon-zzz',
    'cautious233/zzz-auction-predictor',
    'ArticulusTemporis/zzz-auction-tycoon-predictor',
    'LH0310/zzz-auction-viewer'
)
if ($Only.Count -gt 0) {
    $repos = $repos | Where-Object { $r = $_; ($Only | Where-Object { $r -match [regex]::Escape($_) }).Count -gt 0 }
}

New-Item -ItemType Directory -Force -Path $Dest | Out-Null
$headers = @('-H', 'User-Agent: auction-omni-fetch', '-H', 'Accept: application/vnd.github+json')
if ($Token) { $headers += @('-H', "Authorization: token $Token") }

$results = @()
foreach ($repo in $repos) {
    $name = ($repo -split '/')[1]
    Write-Output "-> $repo"
    $ok = $false
    for ($attempt = 1; $attempt -le 3 -and -not $ok; $attempt++) {
        $t0 = Get-Date
        try {
            # 1) 分支名
            $metaRaw = & curl.exe --ssl-no-revoke -sS --max-time 40 @headers "https://api.github.com/repos/$repo" 2>&1
            if ($LASTEXITCODE -ne 0) { throw "repo api exit=$LASTEXITCODE $metaRaw" }
            $meta = $metaRaw | ConvertFrom-Json
            $branch = if ($meta.default_branch) { $meta.default_branch } else { 'main' }
            $pushed = $meta.pushed_at

            # 2) 最新提交（“最新版”的证据）
            $cRaw = & curl.exe --ssl-no-revoke -sS --max-time 40 @headers "https://api.github.com/repos/$repo/commits?per_page=1" 2>&1
            if ($LASTEXITCODE -ne 0) { throw "commits api exit=$LASTEXITCODE" }
            $c = ($cRaw | ConvertFrom-Json)[0]
            $head = $c.sha.Substring(0, 10)
            $headDate = $c.commit.committer.date
            $headMsg = ($c.commit.message -split "`n")[0]

            # 3) 源码包
            $tar = Join-Path $Dest "$name.tar.gz"
            if (Test-Path $tar) { Remove-Item $tar -Force }
            & curl.exe --ssl-no-revoke -sSL --max-time 120 --retry 2 -o $tar "https://codeload.github.com/$repo/tar.gz/refs/heads/$branch" 2>&1 | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "tarball curl exit=$LASTEXITCODE" }
            $size = (Get-Item $tar).Length
            if ($size -le 0) { throw 'tarball 为 0 字节' }

            # 4) 解包到 <name>/
            $outDir = Join-Path $Dest $name
            if (Test-Path $outDir) { Remove-Item $outDir -Recurse -Force }
            New-Item -ItemType Directory -Force -Path $outDir | Out-Null
            $tmpDir = Join-Path $Dest "_x_$name"
            if (Test-Path $tmpDir) { Remove-Item $tmpDir -Recurse -Force }
            New-Item -ItemType Directory -Force -Path $tmpDir | Out-Null
            & tar.exe -xzf $tar -C $tmpDir 2>&1 | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "tar exit=$LASTEXITCODE" }
            $inner = Get-ChildItem $tmpDir -Directory | Select-Object -First 1
            if ($inner) { Move-Item (Join-Path $inner.FullName '*') $outDir -Force }
            Remove-Item $tmpDir -Recurse -Force -ErrorAction SilentlyContinue

            $files = Get-ChildItem $outDir -Recurse -File
            $loc = 0
            foreach ($f in $files) {
                if ($f.Extension -in '.py', '.js', '.ts', '.tsx', '.vue', '.html', '.md', '.json', '.yml', '.yaml') {
                    $loc += (Get-Content -LiteralPath $f.FullName -ErrorAction SilentlyContinue | Measure-Object -Line).Lines
                }
            }
            $secs = [int]((Get-Date) - $t0).TotalSeconds
            $line = "   OK $name branch=$branch head=$head head_date=$headDate pushed_at=$pushed files=$($files.Count) loc=$loc tar=$([int]($size/1KB))KiB ${secs}s try=$attempt msg=$($headMsg.Substring(0, [Math]::Min(60, $headMsg.Length)))"
            Write-Output $line
            $results += $line
            $ok = $true
        }
        catch {
            Write-Output "   ! $name 第 $attempt 次失败：$($_.Exception.Message)"
            Start-Sleep -Seconds (3 * $attempt)
        }
    }
    if (-not $ok) { $results += "   FAIL $name" }
}

Write-Output ''
Write-Output '=== 汇总 ==='
$results | ForEach-Object { Write-Output $_ }
