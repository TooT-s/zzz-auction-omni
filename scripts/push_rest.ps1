# 在 git 协议被墙、但 api.github.com 可通的网络里推送。
#
# 为什么需要它：本机到 github.com:443 的 git 通道会间歇性 `Recv failure: Connection was reset`
# / `Could not connect to server after 21 s`，而 api.github.com 仍返回 200。git 走不通时，
# 用 Git Data API 把本地未推送的提交逐个搬到远端：
#
#   对每个 commit C（远端..HEAD，按时间正序）：
#     a. git ls-tree -r C                    -> C 的 path→blob sha 表（必须 core.quotepath=false）
#     b. 与远端当前 tree 比对                 -> 只上传 sha 不同的文件（二进制安全，走 git cat-file）
#     c. POST git/trees (base_tree=远端 tree) -> 只列改动/删除条目
#     d. POST git/commits                    -> **作者/提交者/时间/信息照抄 C**（消息按字节取）
#     e. PATCH git/refs/heads/<branch>       -> fast-forward 到新提交
#
# d 步照抄元数据是关键：commit sha 由 tree/parent/author/committer/message 共同决定，
# 所以远端 sha 会**等于**本地 sha。之后网络恢复，普通 `git push` 仍是 fast-forward。
#
# 两个已踩过的坑（都由 dry-run 抓到，别再踩）：
#   1. `git ls-tree` 默认 core.quotepath=true，中文路径输出成 "docs/01-\346\234..."，
#      与 API 的真实 UTF-8 路径对不上 -> 会先删再建一堆同内容不同名的副本。
#   2. 提交消息必须按字节取（`git cat-file commit` 的原始字节切 \n\n），
#      用行数组 join 会丢尾部换行 -> commit sha 对不上，远端与本地就此分叉。
#
# 用法：
#   $env:GH_TOKEN = 'ghp_...'          # 需要 contents:write
#   pwsh -File scripts/push_rest.ps1 [-Branch main] [-Repo TooT-s/zzz-auction-omni] [-DryRun]
#
# 退出码：0 成功（远端 sha 与本地 HEAD 一致）/ 1 失败 / 2 用法或环境问题（含工作区不干净）。

[CmdletBinding()]
param(
    [string]$Repo = 'TooT-s/zzz-auction-omni',
    [string]$Branch = 'main',
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$utf8 = New-Object System.Text.UTF8Encoding($false)

function Fail([string]$message, [int]$code = 1) {
    Write-Host "[fail] $message"
    exit $code
}

if (-not $env:GH_TOKEN) { Fail '缺少环境变量 GH_TOKEN（需要 contents:write 权限）' 2 }

# 仓库根目录：给 Get-GitBytes 里的子进程用（见坑 3）。取 git 自己认的 toplevel，
# 而不是 (Get-Location)，这样在子目录里跑也一致。
$repoDir = (& git rev-parse --show-toplevel 2>$null)
if (-not $repoDir) { Fail '当前目录不在 git 工作树里' 2 }
$repoDir = ($repoDir -join '').Trim()

$api = "https://api.github.com/repos/$Repo"
$headers = @{
    Authorization          = "Bearer $($env:GH_TOKEN)"
    Accept                 = 'application/vnd.github+json'
    'X-GitHub-Api-Version' = '2022-11-28'
    'User-Agent'           = 'zzz-auction-omni-push-rest'
}

function Invoke-GitHub([string]$method, [string]$uri, $body = $null) {
    $req = @{
        Method               = $method
        Uri                  = $uri
        Headers              = $headers
        TimeoutSec           = 60
        SkipCertificateCheck = $true
    }
    if ($null -ne $body) {
        $json = $body | ConvertTo-Json -Depth 12 -Compress
        $req.Body = [System.Text.Encoding]::UTF8.GetBytes($json)
        $req.ContentType = 'application/json; charset=utf-8'
    }
    return Invoke-RestMethod @req
}

function Get-GitBytes([string]$sha, [string]$kind = 'blob') {
    # 二进制安全地取 git 对象内容（不要用 shell 里的 Out-String，会改字节）
    #
    # 坑 3：ProcessStartInfo 的子进程 CWD 取的是 .NET 的 [Environment]::CurrentDirectory，
    # 而 PowerShell 的 Set-Location 不会同步它。不显式钉住 WorkDir 时，git 会在**别的目录**
    # 里找对象，报 `fatal: git cat-file <sha>: bad file`（对象其实好好的）。
    # 所以这里既传 -C，又设 WorkingDirectory，双保险。
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = 'git'
    $psi.Arguments = "-C `"$repoDir`" cat-file $kind $sha"
    $psi.WorkingDirectory = $repoDir
    $psi.RedirectStandardOutput = $true
    $psi.UseShellExecute = $false
    $proc = [System.Diagnostics.Process]::Start($psi)
    $ms = New-Object System.IO.MemoryStream
    $proc.StandardOutput.BaseStream.CopyTo($ms)
    $proc.WaitForExit()
    if ($proc.ExitCode -ne 0) { throw "git cat-file $kind $sha 失败" }
    return , $ms.ToArray()
}

function Get-CommitMeta([string]$sha) {
    $bytes = Get-GitBytes $sha 'commit'
    $text = $utf8.GetString($bytes)
    $sep = $text.IndexOf("`n`n")
    if ($sep -lt 0) { throw "提交 $sha 解析失败（没有头部/消息分隔）" }
    $headerLines = $text.Substring(0, $sep) -split "`n"
    $message = $text.Substring($sep + 2)   # 原样保留（含尾部换行）

    $tree = ($headerLines | Where-Object { $_ -like 'tree *' } | Select-Object -First 1).Substring(5)
    $parents = @($headerLines | Where-Object { $_ -like 'parent *' } | ForEach-Object { $_.Substring(7) })
    if ($parents.Count -ne 1) { throw "提交 $sha 有 $($parents.Count) 个父提交，本脚本只处理单父提交" }

    $meta = @{ Tree = $tree; Parent = $parents[0]; Message = $message }
    foreach ($line in $headerLines) {
        if ($line -notlike 'author *' -and $line -notlike 'committer *') { continue }
        $m = [regex]::Match($line, '^(?<role>author|committer)\s+(?<name>.*?)\s+<(?<email>[^>]*)>\s+(?<ts>\d+)\s+(?<tz>[+-]\d{4})$')
        if (-not $m.Success) { throw "无法解析提交元数据：$line" }
        $tz = $m.Groups['tz'].Value
        $sign = if ($tz.StartsWith('-')) { -1 } else { 1 }
        # [int]$tz.Substring(...) 会被解析成 ([int]$tz).Substring(...)——先取值再转型
        $hours = $sign * [int]($tz.Substring(1, 2))
        $minutes = $sign * [int]($tz.Substring(3, 2))
        $offset = New-Object TimeSpan(0, $hours, $minutes, 0)
        $dto = [DateTimeOffset]::FromUnixTimeSeconds([long]$m.Groups['ts'].Value).ToOffset($offset)
        $meta[$m.Groups['role'].Value] = @{
            name  = $m.Groups['name'].Value
            email = $m.Groups['email'].Value
            date  = $dto.ToString('yyyy-MM-ddTHH:mm:sszzz')
        }
    }
    return $meta
}

function Get-TreeMap([string]$sha) {
    $map = @{}
    foreach ($line in (git -c core.quotepath=false ls-tree -r $sha)) {
        $m = [regex]::Match($line, '^(?<mode>\d+)\s+(?<type>\w+)\s+(?<sha>[0-9a-f]{40})\t(?<path>.+)$')
        if (-not $m.Success) { continue }
        if ($m.Groups['path'].Value.StartsWith('"')) { throw "路径仍是转义串（quotepath 未关）：$line" }
        $map[$m.Groups['path'].Value] = [pscustomobject]@{
            Mode = $m.Groups['mode'].Value
            Sha  = $m.Groups['sha'].Value
        }
    }
    return $map
}

# --- 0. 本地状态 ---
$localSha = (git rev-parse HEAD).Trim()
if ((git status --porcelain) -join '') { Fail '工作区不干净：先 commit，再推送（本脚本只搬提交）' 2 }

# --- 1. 远端当前状态 ---
$ref = Invoke-GitHub 'GET' "$api/git/ref/heads/$Branch"
$remoteCommit = $ref.object.sha
Write-Host "[remote] $Branch=$remoteCommit"
if ($remoteCommit -eq $localSha) { Write-Host '[ok] 远端已是最新，无需推送'; exit 0 }

$remoteTree = Invoke-GitHub 'GET' "$api/git/trees/$remoteCommit`?recursive=1"
$remoteBranchTree = $remoteTree.sha
$remoteMap = @{}
foreach ($e in $remoteTree.tree) { if ($e.type -eq 'blob') { $remoteMap[$e.path] = $e.sha } }
Write-Host "[remote] commit=$remoteCommit tree=$remoteBranchTree blob=$($remoteMap.Count)"

$commits = @(git rev-list --reverse "$remoteCommit..HEAD")
if ($commits.Count -eq 0) { Fail "远端 $remoteCommit 与本地 $localSha 无共同待推提交（可能已分叉），请人工确认" 1 }
Write-Host "[plan] 待推送 $($commits.Count) 个提交"

foreach ($sha in $commits) {
    $meta = Get-CommitMeta $sha
    if ($meta.Parent -ne $remoteCommit) {
        Fail "提交 $sha 的父 $($meta.Parent) ≠ 远端当前提交 $remoteCommit：链不连续" 1
    }
    $localMap = Get-TreeMap $sha
    $uploads = @($localMap.Keys | Where-Object { $remoteMap[$_] -ne $localMap[$_].Sha } | Sort-Object)
    $deletes = @($remoteMap.Keys | Where-Object { -not $localMap.ContainsKey($_) } | Sort-Object)
    $title = ($meta.Message -split "`n")[0]
    Write-Host ("[commit] {0} +{1} -{2}  {3}" -f $sha.Substring(0, 8), $uploads.Count, $deletes.Count, $title)

    if ($DryRun) {
        foreach ($p in $uploads) { Write-Host ("   + {0}" -f $p) }
        foreach ($p in $deletes) { Write-Host ("   - {0}" -f $p) }
        $remoteMap = @{}
        foreach ($p in $localMap.Keys) { $remoteMap[$p] = $localMap[$p].Sha }
        $remoteBranchTree = $meta.Tree
        $remoteCommit = $sha
        continue
    }

    $entries = @()
    foreach ($p in $uploads) {
        $b64 = [Convert]::ToBase64String((Get-GitBytes $localMap[$p].Sha 'blob'))
        $blob = Invoke-GitHub 'POST' "$api/git/blobs" @{ content = $b64; encoding = 'base64' }
        if ($blob.sha -ne $localMap[$p].Sha) { Fail "上传后 sha 不一致：$p" 1 }
        $entries += @{ path = $p; mode = $localMap[$p].Mode; type = 'blob'; sha = $localMap[$p].Sha }
    }
    foreach ($p in $deletes) { $entries += @{ path = $p; mode = '100644'; type = 'blob'; sha = $null } }

    $newTree = Invoke-GitHub 'POST' "$api/git/trees" @{ base_tree = $remoteBranchTree; tree = $entries }
    if ($newTree.sha -ne $meta.Tree) { Write-Host "[warn] 新 tree $($newTree.sha) ≠ 本地 $($meta.Tree)" }

    $newCommit = Invoke-GitHub 'POST' "$api/git/commits" @{
        message   = $meta.Message
        tree      = $newTree.sha
        parents   = @($remoteCommit)
        author    = $meta.author
        committer = $meta.committer
    }
    if ($newCommit.sha -ne $sha) {
        Write-Host "[warn] 远端提交 $($newCommit.sha) ≠ 本地 $sha（元数据没完全复刻；后续 git push 可能需要 merge）"
    }
    $patched = Invoke-GitHub 'PATCH' "$api/git/refs/heads/$Branch" @{ sha = $newCommit.sha; force = $false }
    $remoteCommit = $patched.object.sha
    $remoteBranchTree = $newTree.sha
    foreach ($p in $uploads) { $remoteMap[$p] = $localMap[$p].Sha }
    foreach ($p in $deletes) { $remoteMap.Remove($p) }
    Write-Host "[ref] $Branch -> $remoteCommit"
}

if ($DryRun) { Write-Host '[dry-run] 只报告差异，未调用任何写接口'; exit 0 }

if ($remoteCommit -ne $localSha) {
    Write-Host "[fail] 远端 $remoteCommit ≠ 本地 $localSha"
    exit 1
}
Write-Host "[ok] 远端与本地一致：$localSha"
exit 0
