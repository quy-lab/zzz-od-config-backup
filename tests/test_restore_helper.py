"""恢复小脚本 restore_helper.ps1 的测试：在假的工作目录里真跑一遍 PowerShell。"""

import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest
from config_backup import backup_core
from config_backup.backup_core import KIND_AUTO, BackupOptions, RestoreOptions
from helpers import TRACKED, make_work_dir, read, write

pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='恢复小脚本只在 Windows 上运行')

SCRIPT = Path(__file__).resolve().parents[1] / 'config_backup' / 'restore_helper.ps1'
T0 = datetime(2026, 12, 3, 10, 0, 0)


def _snapshot(work: Path) -> dict[str, str]:
    """工作目录里所有文件的内容（相对路径 → 内容）。"""
    return {
        p.relative_to(work).as_posix(): p.read_text(encoding='utf-8')
        for p in work.rglob('*') if p.is_file()
    }


def _prepare(tmp_path: Path, options: RestoreOptions, wait_pid: int, timeout: int) -> tuple[Path, Path, dict, Path]:
    """备份 → 改设置 → 准备恢复。返回 (工作目录, 清单文件, 备份时的快照, 结果文件)。"""
    work = make_work_dir(tmp_path)
    before = _snapshot(work)
    backup = backup_core.create_backup(work, tmp_path / 'backups', KIND_AUTO, BackupOptions(), TRACKED, now=T0)

    write(work / 'config/env.yml', 'auto_update_code: true\n')
    (work / 'config/auto_battle/我的配队.yml').unlink()
    write(work / 'config/02/game_account.yml', 'account: b\n')
    write(work / 'config/project.yml', 'project: 2\n')
    write(work / 'plugin_data/other_plugin/new.json', '{}')
    write(work / 'plugins/.dev/my_repo/my_plugin/factory.py', '# v2\n')
    # 模拟 .git 里的只读文件
    git_obj = work / 'plugins/.dev/my_repo/.git/HEAD'
    git_obj.chmod(0o444)

    job = work / 'plugin_data' / 'config_backup' / 'restore_job'
    plan = backup_core.prepare_restore(work, backup.info.path, job, options, TRACKED)
    plan_path = job / 'plan.json'
    result_file = work / 'plugin_data' / 'config_backup' / 'last_restore_result.json'
    backup_core.write_plan_file(plan, plan_path, wait_pid=wait_pid, wait_timeout_seconds=timeout,
                                launcher_path='', result_file=result_file, log_file=job / 'restore.log')
    return work, plan_path, before, result_file


def _run_helper(plan_path: Path) -> int:
    # 和插件一样，复制成带 BOM 的 UTF-8 再运行
    script = plan_path.parent / 'restore_helper.ps1'
    script.write_text(SCRIPT.read_text(encoding='utf-8-sig'), encoding='utf-8-sig')
    proc = subprocess.run(
        ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
         '-File', str(script), '-PlanFile', str(plan_path)],
        capture_output=True, timeout=120,
    )
    return proc.returncode


def _read_result(result_file: Path) -> dict:
    return json.loads(result_file.read_text(encoding='utf-8-sig'))


def test_restore_config_and_plugin_data(tmp_path: Path) -> None:
    work, plan_path, before, result_file = _prepare(tmp_path, RestoreOptions(), wait_pid=0, timeout=30)

    assert _run_helper(plan_path) == 0
    result = _read_result(result_file)
    assert result['ok'] is True, result['message']

    after = _snapshot(work)
    # config 里的用户文件和备份时一模一样
    for rel, text in before.items():
        if rel.startswith('config/') and rel not in TRACKED:
            assert after.get(rel) == text, rel
    assert 'config/02/game_account.yml' not in after
    assert not (work / 'config/02').exists()   # 空目录也清掉
    # 程序自带的文件不碰
    assert read(work / 'config/project.yml') == 'project: 2\n'
    # 插件数据整个换回备份时的样子
    assert 'plugin_data/other_plugin/new.json' not in after
    # 开发版插件默认不恢复
    assert read(work / 'plugins/.dev/my_repo/my_plugin/factory.py') == '# v2\n'
    # 移走的文件留在 moved 里
    moved = work / 'plugin_data/config_backup/restore_job/moved'
    assert read(moved / 'config/02/game_account.yml') == 'account: b\n'
    assert (moved / 'plugin_data/other_plugin/new.json').exists()


def test_restore_dev_plugins_with_readonly_files(tmp_path: Path) -> None:
    options = RestoreOptions(restore_dev_plugins=True)
    work, plan_path, before, result_file = _prepare(tmp_path, options, wait_pid=0, timeout=30)

    assert _run_helper(plan_path) == 0
    assert _read_result(result_file)['ok'] is True
    assert read(work / 'plugins/.dev/my_repo/my_plugin/factory.py') == '# v1\n'
    assert read(work / 'plugins/.dev/my_repo/.git/HEAD') == 'ref: refs/heads/main\n'
    # 缓存没备份，也就不会放回来
    assert not (work / 'plugins/.dev/my_repo/my_plugin/__pycache__').exists()


def test_wait_for_process_exit(tmp_path: Path) -> None:
    sleeper = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3)'])
    work, plan_path, _, result_file = _prepare(tmp_path, RestoreOptions(), wait_pid=sleeper.pid, timeout=60)

    start = time.monotonic()
    assert _run_helper(plan_path) == 0
    assert sleeper.poll() is not None
    assert time.monotonic() - start >= 1
    assert _read_result(result_file)['ok'] is True
    assert read(work / 'config/env.yml') == 'auto_update_code: false\n'


def test_timeout_leaves_files_untouched(tmp_path: Path) -> None:
    sleeper = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    try:
        work, plan_path, _, result_file = _prepare(tmp_path, RestoreOptions(), wait_pid=sleeper.pid, timeout=2)
        snapshot = _snapshot(work)

        assert _run_helper(plan_path) == 2
        result = _read_result(result_file)
        assert result['ok'] is False
        assert result['stage'] == 'wait'
        # 除了插件自己的临时目录和结果文件，别的文件都没动
        def user_files(snap: dict[str, str]) -> dict[str, str]:
            return {k: v for k, v in snap.items() if not k.startswith('plugin_data/config_backup/')}

        assert user_files(_snapshot(work)) == user_files(snapshot)
    finally:
        sleeper.kill()
