"""把设置、核心逻辑和一条龙串起来：自动备份、手动备份、发起恢复。"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import threading
import time
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from one_dragon.utils import os_utils
from one_dragon.utils.log_utils import log

from . import backup_core, const
from .backup_core import (
    KIND_AUTO,
    KIND_PRE_RESTORE,
    BackupInfo,
    BackupOptions,
    BackupResult,
    RestoreOptions,
)
from .backup_settings import BackupSettings

if TYPE_CHECKING:
    from one_dragon.base.operation.one_dragon_context import OneDragonContext

LOCK_FILE_NAME = '.config_backup.lock'
LOCK_STALE_SECONDS = 600
"""锁文件超过这个秒数还在，认为是上次异常退出留下的，可以删"""

RESTORE_WAIT_SECONDS = 180
"""恢复小脚本最多等一条龙退出多少秒"""

HELPER_SCRIPT_NAME = 'restore_helper.ps1'

_SERVICE_ATTR = '_config_backup_service'
_STARTUP_ATTR = '_config_backup_startup_done'


class BackupBusyError(RuntimeError):
    """另一个备份正在进行。"""


class _FileLock:
    """跨进程的简单文件锁：创建成功就算拿到锁。

    一条龙界面和 MCP 服务等多个进程可能同时加载本插件，用它避免同时写备份。
    """

    def __init__(self, path: Path) -> None:
        self.path: Path = path

    def _try_create(self) -> bool:
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        try:
            os.write(fd, str(os.getpid()).encode('ascii'))
        finally:
            os.close(fd)
        return True

    def __enter__(self) -> _FileLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self._try_create():
            return self
        try:
            age = time.time() - self.path.stat().st_mtime
        except FileNotFoundError:
            age = LOCK_STALE_SECONDS
        if age >= LOCK_STALE_SECONDS:
            self.path.unlink(missing_ok=True)
            if self._try_create():
                return self
        raise BackupBusyError('另一个备份正在进行，请稍后再试')

    def __exit__(self, exc_type, exc, tb) -> None:
        self.path.unlink(missing_ok=True)


def _read_plugin_version() -> str:
    try:
        data = json.loads((Path(__file__).parent / 'plugin.json').read_text(encoding='utf-8'))
        return str(data.get('version', ''))
    except Exception:
        return ''


def find_other_onedragon_processes(work_dir: Path, self_pid: int) -> list[str]:
    """找出程序文件在工作目录里的其他进程（不包括自己和自己的上级进程）。

    Args:
        work_dir: 一条龙的工作目录
        self_pid: 当前进程号

    Returns:
        「进程名(进程号)」列表
    """
    try:
        import psutil
    except ImportError:
        return []

    skip_pids = {self_pid}
    with contextlib.suppress(Exception):
        skip_pids.update(p.pid for p in psutil.Process(self_pid).parents())

    prefix = str(work_dir.resolve()).rstrip('\\/').lower() + os.sep
    found: list[str] = []
    for proc in psutil.process_iter(['pid', 'name', 'exe']):
        try:
            if proc.info['pid'] in skip_pids:
                continue
            exe = (proc.info.get('exe') or '').lower()
            if exe.startswith(prefix):
                found.append(f"{proc.info['name']}({proc.info['pid']})")
        except Exception:
            continue
    return found


def _powershell_path() -> str:
    system_root = os.environ.get('SYSTEMROOT', r'C:\Windows')
    path = Path(system_root) / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    return str(path) if path.exists() else 'powershell.exe'


def launch_restore_helper(script_path: Path, plan_path: Path) -> None:
    """启动恢复小脚本（独立进程，一条龙退出后它还在）。"""
    env = os.environ.copy()
    # 小脚本最后会重新打开启动器，启动器必须重新初始化，不能沿用当前进程的环境
    env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    args = [
        _powershell_path(), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
        '-File', str(script_path), '-PlanFile', str(plan_path),
    ]
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    try:
        # 旧版启动器会把子进程放进「启动器退出就一起结束」的作业里，要从里面脱离出来
        subprocess.Popen(args, cwd=str(script_path.parent), env=env, close_fds=True,
                         creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB)
    except OSError:
        subprocess.Popen(args, cwd=str(script_path.parent), env=env, close_fds=True, creationflags=flags)


class BackupService:
    """配置备份的各种操作。每个进程一个，挂在上下文上（见 get_backup_service）。"""

    def __init__(self, work_dir: Path, data_dir: Path) -> None:
        self.work_dir: Path = work_dir
        self.data_dir: Path = data_dir
        self.settings: BackupSettings = BackupSettings(data_dir / 'settings.yml')
        self.plugin_version: str = _read_plugin_version()
        self._lock: threading.Lock = threading.Lock()

    @property
    def default_backup_dir(self) -> Path:
        return self.data_dir / 'backups'

    @property
    def backup_dir(self) -> Path:
        custom = self.settings.backup_dir.strip()
        return Path(custom) if custom else self.default_backup_dir

    @property
    def job_dir(self) -> Path:
        """恢复时用的临时目录"""
        return self.data_dir / 'restore_job'

    @property
    def result_file(self) -> Path:
        """恢复小脚本写结果的文件"""
        return self.data_dir / 'last_restore_result.json'

    def backup_options(self) -> BackupOptions:
        return BackupOptions(
            include_plugin_data=self.settings.include_plugin_data,
            include_dev_plugins=self.settings.include_dev_plugins,
            own_app_id=const.APP_ID,
        )

    def list_backups(self) -> list[BackupInfo]:
        return backup_core.list_backups(self.backup_dir)

    def _cleanup_temp_files(self) -> None:
        """删掉上次异常退出留下的半截备份。"""
        if not self.backup_dir.is_dir():
            return
        for path in self.backup_dir.glob(f'{backup_core.BACKUP_PREFIX}*.zip.tmp'):
            try:
                if time.time() - path.stat().st_mtime > LOCK_STALE_SECONDS:
                    path.unlink()
            except OSError:
                continue

    def _backup_locked(self, kind: str, protect: list[Path] | None = None) -> BackupResult:
        """拿到锁以后调用：打一份备份，再删掉多余的旧备份。"""
        self._cleanup_temp_files()
        tracked = backup_core.load_tracked_files(self.work_dir)
        meta = {
            'code_version': backup_core.get_code_version(self.work_dir),
            'plugin_version': self.plugin_version,
            'work_dir': str(self.work_dir),
        }
        result = backup_core.create_backup(
            work_dir=self.work_dir,
            backup_dir=self.backup_dir,
            kind=kind,
            options=self.backup_options(),
            tracked=tracked,
            meta=meta,
        )
        deleted = backup_core.rotate_backups(
            self.backup_dir, self.settings.keep_count, protect=[result.info.path, *(protect or [])]
        )
        log.info(f'[配置备份] 已备份 {result.file_count} 个文件到 {result.info.path}')
        if result.skipped:
            log.warning(f'[配置备份] 有 {len(result.skipped)} 个文件读不了，已跳过：{result.skipped[:5]}')
        for path in deleted:
            log.info(f'[配置备份] 超过 {self.settings.keep_count} 份，删掉旧备份 {path.name}')
        return result

    def make_backup(self, kind: str, protect: list[Path] | None = None) -> BackupResult:
        """打一份备份。另一个备份正在进行时抛出 BackupBusyError。"""
        if not self._lock.acquire(blocking=False):
            raise BackupBusyError('另一个备份正在进行，请稍后再试')
        try:
            with _FileLock(self.backup_dir / LOCK_FILE_NAME):
                return self._backup_locked(kind, protect)
        finally:
            self._lock.release()

    def auto_backup(self) -> tuple[bool, str]:
        """自动备份：今天已经有自动备份就跳过。打开程序时和跑一条龙时都调它，合计一天最多一次。

        Returns:
            (这次有没有备份, 给人看的说明)
        """
        busy_message = '另一个备份正在进行，这次跳过'
        if not self._lock.acquire(blocking=False):
            return False, busy_message
        try:
            with _FileLock(self.backup_dir / LOCK_FILE_NAME):
                if backup_core.has_backup_on(self.backup_dir, date.today(), KIND_AUTO):
                    return False, '今天已经自动备份过了'
                result = self._backup_locked(KIND_AUTO)
                return True, f'已备份 {result.file_count} 个文件：{result.info.path.name}'
        except BackupBusyError:
            return False, busy_message
        finally:
            self._lock.release()

    def on_startup(self) -> None:
        """程序启动、插件加载时调用一次：记录上次恢复结果；按设置在后台自动备份。"""
        result = self.read_last_restore_result()
        if result is not None:
            level = log.info if result.get('ok') else log.warning
            level(f"[配置备份] 上次恢复：{result.get('message', '')}")

        if not self.settings.auto_backup_on_startup:
            return
        thread = threading.Thread(target=self._startup_backup, name='config_backup_startup', daemon=True)
        thread.start()

    def _startup_backup(self) -> None:
        try:
            _, message = self.auto_backup()
            log.info(f'[配置备份] 打开程序时自动备份：{message}')
        except Exception:
            log.error('[配置备份] 打开程序时自动备份失败', exc_info=True)

    def read_last_restore_result(self) -> dict | None:
        """读出上次恢复的结果，没有时返回 None。"""
        try:
            data = json.loads(self.result_file.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def clear_last_restore_result(self) -> None:
        self.result_file.unlink(missing_ok=True)

    def check_can_restore(self, ctx: OneDragonContext) -> str | None:
        """检查现在能不能恢复。

        Returns:
            不能恢复的原因；可以恢复时返回 None
        """
        if not ctx.run_context.is_context_stop:
            return '有任务正在运行，请先停止再恢复。'
        others = find_other_onedragon_processes(self.work_dir, os.getpid())
        if others:
            return f"还有其他一条龙相关的程序在运行：{', '.join(others)}。请先关掉它们再恢复。"
        return None

    def _install_helper_script(self) -> Path:
        """把恢复小脚本复制到临时目录。

        复制出来再运行：恢复开发版插件时，插件目录本身会被替换。
        写成带 BOM 的 UTF-8，Windows PowerShell 5.1 才能正确读中文。
        """
        source = Path(__file__).parent / HELPER_SCRIPT_NAME
        target = self.job_dir / HELPER_SCRIPT_NAME
        target.write_text(source.read_text(encoding='utf-8-sig'), encoding='utf-8-sig')
        return target

    def start_restore(self, backup_path: Path, relaunch: bool) -> BackupResult:
        """发起恢复：准备文件和清单、做恢复前备份、启动恢复小脚本。

        调用方随后要关闭一条龙，小脚本等一条龙退出后才动文件。

        Args:
            backup_path: 要恢复的备份
            relaunch: 恢复完是否自动重新打开一条龙

        Returns:
            恢复前备份的结果
        """
        backup_core.remove_tree(self.job_dir)
        self.job_dir.mkdir(parents=True)

        options = RestoreOptions(
            restore_plugin_data=self.settings.restore_plugin_data,
            restore_dev_plugins=self.settings.restore_dev_plugins,
            own_app_id=const.APP_ID,
        )
        tracked = backup_core.load_tracked_files(self.work_dir)
        plan = backup_core.prepare_restore(self.work_dir, backup_path, self.job_dir, options, tracked)

        # 先准备清单再做恢复前备份：备份文件坏了的话，不会白白多一份恢复前备份
        pre_restore = self.make_backup(KIND_PRE_RESTORE, protect=[backup_path])

        launcher = ''
        if relaunch:
            from one_dragon.utils.app_utils import get_launcher_path
            launcher_path = get_launcher_path()
            if launcher_path.exists():
                launcher = str(launcher_path)

        plan_path = self.job_dir / 'plan.json'
        backup_core.write_plan_file(
            plan,
            plan_path,
            wait_pid=os.getpid(),
            wait_timeout_seconds=RESTORE_WAIT_SECONDS,
            launcher_path=launcher,
            result_file=self.result_file,
            log_file=self.job_dir / 'restore.log',
        )
        script_path = self._install_helper_script()
        self.clear_last_restore_result()
        launch_restore_helper(script_path, plan_path)
        log.info(f'[配置备份] 已启动恢复小脚本，等一条龙退出后恢复 {backup_path.name}')
        return pre_restore


def get_backup_service(ctx: OneDragonContext) -> BackupService:
    """取当前进程的备份服务。挂在上下文上，插件刷新（重新加载代码）后仍是同一个。"""
    service = getattr(ctx, _SERVICE_ATTR, None)
    if service is None:
        service = BackupService(
            work_dir=Path(os_utils.get_work_dir()),
            data_dir=ctx.get_plugin_data_dir(const.APP_ID),
        )
        setattr(ctx, _SERVICE_ATTR, service)
    return service


def run_startup_once(ctx: OneDragonContext) -> None:
    """每个进程只在第一次加载插件时做启动时的事情（插件刷新时不再做）。"""
    if getattr(ctx, _STARTUP_ATTR, False):
        return
    setattr(ctx, _STARTUP_ATTR, True)
    get_backup_service(ctx).on_startup()
