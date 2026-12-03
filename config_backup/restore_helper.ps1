# 配置备份插件的恢复小脚本。
#
# 插件在关闭一条龙之前启动本脚本。本脚本：
#   1. 等一条龙完全退出（超时就放弃，什么文件都不动）；
#   2. 按清单把文件换成备份里的；
#   3. 把结果写进结果文件，再重新打开一条龙。
#
# 清单由插件的 Python 代码算好（backup_core.prepare_restore），这里只照着执行：
#   replace_dirs  整个移走的目录（随后放回备份里的版本）
#   delete_files  移走的文件（备份里没有、现在多出来的设置文件）
#   copy_files    从临时目录放回工作目录的文件
# 移走的东西放在 <job_dir>\moved\ 下，不直接删除，出问题还能找回来。

param(
    [Parameter(Mandatory = $true)][string]$PlanFile
)

$ErrorActionPreference = 'Stop'
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

$plan = [IO.File]::ReadAllText($PlanFile, [Text.Encoding]::UTF8) | ConvertFrom-Json
$script:LogFile = [string]$plan.log_file

function Write-Log([string]$Message) {
    $line = '[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    [IO.File]::AppendAllText($script:LogFile, $line + [Environment]::NewLine, $Utf8NoBom)
}

function Write-Result([bool]$Ok, [string]$Message, [hashtable]$Extra) {
    $data = [ordered]@{
        ok          = $Ok
        message     = $Message
        finished_at = (Get-Date -Format 'yyyy-MM-ddTHH:mm:ss')
        backup_path = [string]$plan.backup_path
        job_dir     = [string]$plan.job_dir
    }
    if ($Extra) {
        foreach ($key in $Extra.Keys) { $data[$key] = $Extra[$key] }
    }
    $json = $data | ConvertTo-Json -Depth 4
    [IO.File]::WriteAllText([string]$plan.result_file, $json, $Utf8NoBom)
    Write-Log "结果：ok=$Ok $Message"
}

function Convert-RelPath([string]$Rel) {
    return $Rel.Replace('/', '\')
}

function Get-OneDragonProcess([string]$WorkDir) {
    # 找出程序文件在工作目录里的进程（启动器、开发环境的 python 等），不包括本脚本
    $prefix = $WorkDir.TrimEnd('\') + '\'
    $found = @()
    foreach ($p in Get-Process -ErrorAction SilentlyContinue) {
        if ($p.Id -eq $PID) { continue }
        $path = $null
        try { $path = $p.Path } catch { $path = $null }
        if ($path -and $path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            $found += $p
        }
    }
    return $found
}

function Remove-EmptyParent([string]$FilePath, [string]$StopDir) {
    # 移走文件后，把空出来的上级目录也删掉，最多删到 StopDir（不含）
    $stop = $StopDir.TrimEnd('\')
    $dir = [IO.Path]::GetDirectoryName($FilePath)
    while ($dir -and $dir.Length -gt $stop.Length -and $dir.StartsWith($stop + '\', [StringComparison]::OrdinalIgnoreCase)) {
        if (-not [IO.Directory]::Exists($dir)) { break }
        $hasEntry = [IO.Directory]::EnumerateFileSystemEntries($dir).GetEnumerator().MoveNext()
        if ($hasEntry) { break }
        [IO.Directory]::Delete($dir)
        $dir = [IO.Path]::GetDirectoryName($dir)
    }
}

Write-Log "开始恢复：$($plan.backup_path)"

$workDir = [string]$plan.work_dir
$jobDir = [string]$plan.job_dir
$stagingDir = [string]$plan.staging_dir
$movedRoot = [IO.Path]::Combine($jobDir, 'moved')
$deadline = (Get-Date).AddSeconds([int]$plan.wait_timeout_seconds)

# ---------- 1. 等一条龙退出 ----------
$waitPid = [int]$plan.wait_pid
if ($waitPid -gt 0) {
    Write-Log "等待一条龙退出（进程号 $waitPid）"
    while ((Get-Date) -lt $deadline) {
        $proc = Get-Process -Id $waitPid -ErrorAction SilentlyContinue
        if (-not $proc) { break }
        Start-Sleep -Milliseconds 500
    }
    if (Get-Process -Id $waitPid -ErrorAction SilentlyContinue) {
        Write-Result $false '一条龙一直没有退出，已取消恢复，所有文件都没动。' @{ stage = 'wait' }
        exit 2
    }
}

Write-Log '确认没有其他一条龙进程'
$others = @(Get-OneDragonProcess $workDir)
while ($others.Count -gt 0 -and (Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    $others = @(Get-OneDragonProcess $workDir)
}
if ($others.Count -gt 0) {
    $names = ($others | ForEach-Object { '{0}({1})' -f $_.ProcessName, $_.Id }) -join ', '
    Write-Result $false "还有一条龙相关的程序没退出：$names。已取消恢复，所有文件都没动。" @{ stage = 'wait' }
    exit 2
}

# ---------- 2. 换文件 ----------
$copied = 0
$deleted = 0
$replaced = 0
$stage = 'replace'
try {
    foreach ($rel in @($plan.replace_dirs)) {
        $src = [IO.Path]::Combine($workDir, (Convert-RelPath $rel))
        if (-not [IO.Directory]::Exists($src)) { continue }
        $dst = [IO.Path]::Combine($movedRoot, (Convert-RelPath $rel))
        [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dst))
        [IO.Directory]::Move($src, $dst)
        $replaced += 1
        Write-Log "移走目录：$rel"
    }

    $stage = 'delete'
    $configRoot = [IO.Path]::Combine($workDir, 'config')
    foreach ($rel in @($plan.delete_files)) {
        $src = [IO.Path]::Combine($workDir, (Convert-RelPath $rel))
        if (-not [IO.File]::Exists($src)) { continue }
        $dst = [IO.Path]::Combine($movedRoot, (Convert-RelPath $rel))
        [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dst))
        [IO.File]::Move($src, $dst)
        Remove-EmptyParent $src $configRoot
        $deleted += 1
        Write-Log "移走文件：$rel"
    }

    $stage = 'copy'
    foreach ($rel in @($plan.copy_files)) {
        $src = [IO.Path]::Combine($stagingDir, (Convert-RelPath $rel))
        $dst = [IO.Path]::Combine($workDir, (Convert-RelPath $rel))
        [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dst))
        if ([IO.File]::Exists($dst)) {
            [IO.File]::SetAttributes($dst, [IO.FileAttributes]::Normal)
        }
        [IO.File]::Copy($src, $dst, $true)
        $copied += 1
    }
    Write-Log "放回文件 $copied 个"

    $stage = 'done'
    $okMessage = "恢复完成：放回 $copied 个文件，移走 $deleted 个多余文件，替换 $replaced 个插件目录。"
    Write-Result $true $okMessage @{ copied = $copied; deleted = $deleted; replaced = $replaced }
    $exitCode = 0
}
catch {
    $err = $_.Exception.Message
    $failMessage = "恢复到一半出错（步骤 $stage）：$err。移走的文件在 $movedRoot，也可以用「恢复前」那份备份再恢复一次。"
    Write-Result $false $failMessage @{ stage = $stage; copied = $copied; deleted = $deleted; replaced = $replaced }
    $exitCode = 1
}

# ---------- 3. 重新打开一条龙 ----------
$launcher = [string]$plan.launcher_path
if ($launcher -and [IO.File]::Exists($launcher)) {
    Write-Log "重新打开：$launcher"
    try {
        Start-Process -FilePath $launcher -WorkingDirectory $workDir
    }
    catch {
        Write-Log "重新打开失败：$($_.Exception.Message)"
    }
}

exit $exitCode
