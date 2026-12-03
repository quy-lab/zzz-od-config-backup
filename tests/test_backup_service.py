"""backup_service 的单元测试：每天一次的自动备份、锁、保留份数、发起恢复。"""

import os
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from config_backup import backup_core, backup_service
from config_backup.backup_core import KIND_AUTO, KIND_MANUAL, KIND_PRE_RESTORE
from config_backup.backup_service import LOCK_FILE_NAME, BackupBusyError, BackupService
from helpers import make_work_dir, write


def _make_service(tmp_path: Path) -> tuple[Path, BackupService]:
    work = make_work_dir(tmp_path)
    service = BackupService(work_dir=work, data_dir=work / 'plugin_data' / 'config_backup')
    return work, service


def test_default_backup_dir_and_custom_dir(tmp_path: Path) -> None:
    work, service = _make_service(tmp_path)
    assert service.backup_dir == work / 'plugin_data' / 'config_backup' / 'backups'

    service.settings.backup_dir = str(tmp_path / '外面的备份')
    assert service.backup_dir == tmp_path / '外面的备份'
    # 设置写在 plugin_data 里，重新读出来还在
    again = BackupService(work_dir=work, data_dir=work / 'plugin_data' / 'config_backup')
    assert again.backup_dir == tmp_path / '外面的备份'


def test_auto_backup_once_per_day(tmp_path: Path) -> None:
    _, service = _make_service(tmp_path)

    done, _ = service.auto_backup()
    assert done
    done, message = service.auto_backup()
    assert not done
    assert '今天已经' in message
    assert [b.kind for b in service.list_backups()] == [KIND_AUTO]

    # 手动备份不占自动备份的名额
    service.make_backup(KIND_MANUAL)
    assert sorted(b.kind for b in service.list_backups()) == [KIND_AUTO, KIND_MANUAL]


def test_keep_count(tmp_path: Path) -> None:
    _, service = _make_service(tmp_path)
    service.settings.keep_count = 2
    made = [service.make_backup(KIND_MANUAL).info.path for _ in range(4)]
    # 很可能在同一秒内做完，留下的必须是最后两份
    assert [b.path for b in service.list_backups()] == [made[3], made[2]]


def test_lock_from_other_process(tmp_path: Path) -> None:
    _, service = _make_service(tmp_path)
    lock = service.backup_dir / LOCK_FILE_NAME
    write(lock, '99999')

    with pytest.raises(BackupBusyError):
        service.make_backup(KIND_MANUAL)
    done, message = service.auto_backup()
    assert not done
    assert '正在进行' in message

    # 很久以前留下的锁当作异常退出的残留，可以接着备份
    old = time.time() - backup_service.LOCK_STALE_SECONDS - 10
    os.utime(lock, (old, old))
    service.make_backup(KIND_MANUAL)
    assert not lock.exists()


def test_check_can_restore(tmp_path: Path) -> None:
    _, service = _make_service(tmp_path)
    running_ctx = SimpleNamespace(run_context=SimpleNamespace(is_context_stop=False))
    idle_ctx = SimpleNamespace(run_context=SimpleNamespace(is_context_stop=True))

    assert '正在运行' in service.check_can_restore(running_ctx)
    assert service.check_can_restore(idle_ctx) is None


def test_start_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work, service = _make_service(tmp_path)
    service.settings.keep_count = 1
    oldest = service.make_backup(KIND_MANUAL).info.path
    write(service.result_file, '{"ok": false}')

    launched: list[tuple[Path, Path]] = []
    monkeypatch.setattr(backup_service, 'launch_restore_helper', lambda s, p: launched.append((s, p)))

    pre = service.start_restore(oldest, relaunch=False)

    # 恢复前备份做好了；只留 1 份，但正要恢复的那份不能被删
    assert pre.info.kind == KIND_PRE_RESTORE
    assert oldest.exists()
    assert pre.info.path.exists()
    # 小脚本复制成带 BOM 的 UTF-8，清单写好了，上次的结果清掉了
    script, plan = launched[0]
    assert script.read_bytes().startswith(b'\xef\xbb\xbf')
    assert plan == service.job_dir / 'plan.json'
    assert plan.exists()
    assert not service.result_file.exists()
    staged = service.job_dir / 'staging' / 'config' / 'env.yml'
    assert staged.exists()


def test_start_restore_bad_zip_makes_no_pre_restore_backup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, service = _make_service(tmp_path)
    bad = service.backup_dir / 'config_backup_20261203_100000_manual.zip'
    write(bad, 'not a zip')
    monkeypatch.setattr(backup_service, 'launch_restore_helper', lambda s, p: None)

    with pytest.raises(zipfile.BadZipFile):
        service.start_restore(bad, relaunch=False)
    assert [b.kind for b in backup_core.list_backups(service.backup_dir)] == [KIND_MANUAL]
