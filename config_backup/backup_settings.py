from pathlib import Path

from one_dragon.base.config.yaml_operator import YamlOperator


class BackupSettings(YamlOperator):
    """配置备份插件自己的设置。

    存在 ``plugin_data/config_backup/settings.yml``，不放 ``config/``：
    放在 ``config/`` 的话，设置会被一起备份，恢复时还会被旧设置覆盖。
    """

    DEFAULT_KEEP_COUNT: int = 15

    def __init__(self, file_path: Path) -> None:
        YamlOperator.__init__(self, str(file_path))

    @property
    def backup_dir(self) -> str:
        """备份放在哪个目录；空字符串表示用默认目录 plugin_data/config_backup/backups"""
        return str(self.get('backup_dir', '') or '')

    @backup_dir.setter
    def backup_dir(self, new_value: str) -> None:
        self.update('backup_dir', new_value)

    @property
    def keep_count(self) -> int:
        """最多保留几份备份"""
        try:
            return max(1, int(self.get('keep_count', self.DEFAULT_KEEP_COUNT)))
        except (TypeError, ValueError):
            return self.DEFAULT_KEEP_COUNT

    @keep_count.setter
    def keep_count(self, new_value: int) -> None:
        self.update('keep_count', int(new_value))

    @property
    def auto_backup_on_startup(self) -> bool:
        """打开程序时自动备份（和跑一条龙时的自动备份合计一天最多一次）"""
        return bool(self.get('auto_backup_on_startup', True))

    @auto_backup_on_startup.setter
    def auto_backup_on_startup(self, new_value: bool) -> None:
        self.update('auto_backup_on_startup', new_value)

    @property
    def include_plugin_data(self) -> bool:
        """备份时带上 plugin_data（其他插件的数据）"""
        return bool(self.get('include_plugin_data', True))

    @include_plugin_data.setter
    def include_plugin_data(self, new_value: bool) -> None:
        self.update('include_plugin_data', new_value)

    @property
    def include_dev_plugins(self) -> bool:
        """备份时带上 plugins/.dev（开发版插件）"""
        return bool(self.get('include_dev_plugins', True))

    @include_dev_plugins.setter
    def include_dev_plugins(self, new_value: bool) -> None:
        self.update('include_dev_plugins', new_value)

    @property
    def restore_plugin_data(self) -> bool:
        """恢复时也恢复 plugin_data"""
        return bool(self.get('restore_plugin_data', True))

    @restore_plugin_data.setter
    def restore_plugin_data(self, new_value: bool) -> None:
        self.update('restore_plugin_data', new_value)

    @property
    def restore_dev_plugins(self) -> bool:
        """恢复时也恢复 plugins/.dev（会把开发版插件的代码换回备份时的样子）"""
        return bool(self.get('restore_dev_plugins', False))

    @restore_dev_plugins.setter
    def restore_dev_plugins(self, new_value: bool) -> None:
        self.update('restore_dev_plugins', new_value)

    @property
    def relaunch_after_restore(self) -> bool:
        """恢复完自动重新打开一条龙"""
        return bool(self.get('relaunch_after_restore', True))

    @relaunch_after_restore.setter
    def relaunch_after_restore(self, new_value: bool) -> None:
        self.update('relaunch_after_restore', new_value)
