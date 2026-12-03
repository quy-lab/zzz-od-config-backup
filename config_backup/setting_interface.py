"""配置备份的设置页：立即备份、备份列表与恢复、各项设置。

从一条龙列表里「配置备份」卡片的齿轮进入。
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QFileDialog, QWidget
from qfluentwidgets import (
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    MessageBox,
    PushButton,
    SettingCardGroup,
)

from one_dragon.utils.log_utils import log
from one_dragon_qt.services.app_setting.app_setting_provider import GroupIdMixin
from one_dragon_qt.utils.config_utils import get_prop_adapter
from one_dragon_qt.widgets.column import Column
from one_dragon_qt.widgets.setting_card.multi_push_setting_card import (
    MultiPushSettingCard,
)
from one_dragon_qt.widgets.setting_card.push_setting_card import PushSettingCard
from one_dragon_qt.widgets.setting_card.spin_box_setting_card import SpinBoxSettingCard
from one_dragon_qt.widgets.setting_card.switch_setting_card import SwitchSettingCard
from one_dragon_qt.widgets.vertical_scroll_interface import VerticalScrollInterface
from zzz_od.context.zzz_context import ZContext

from . import backup_core
from .backup_core import KIND_MANUAL, BackupInfo
from .backup_service import BackupService, get_backup_service


class _BackupSignals(QObject):
    """后台线程做完备份后通知界面。"""

    backup_done = Signal(bool, str)


class ConfigBackupSettingInterface(VerticalScrollInterface, GroupIdMixin):

    def __init__(self, ctx: ZContext, parent: QWidget | None = None) -> None:
        VerticalScrollInterface.__init__(
            self,
            content_widget=None,
            object_name='config_backup_setting_interface',
            nav_text_cn='配置备份',
            parent=parent,
        )
        self.ctx: ZContext = ctx
        self.service: BackupService = get_backup_service(ctx)
        self._signals: _BackupSignals = _BackupSignals()
        self._signals.backup_done.connect(self._on_backup_done)
        self._backup_running: bool = False

    # ---------------- 界面 ----------------

    def get_content_widget(self) -> QWidget:
        content = Column(spacing=8)

        # 上次恢复结果（没有时隐藏）
        self.restore_result_card = PushSettingCard(
            icon=FluentIcon.HISTORY, title='上次恢复', content='', text='不再显示',
        )
        self.restore_result_card.clicked.connect(self._on_clear_restore_result)
        content.add_widget(self.restore_result_card)

        backup_group = SettingCardGroup('备份')
        content.add_widget(backup_group)

        self.backup_now_card = PushSettingCard(
            icon=FluentIcon.SAVE, title='立即备份', content='', text='立即备份',
        )
        self.backup_now_card.clicked.connect(self._on_backup_now)
        backup_group.addSettingCard(self.backup_now_card)

        self.choose_dir_btn = PushButton(text='更改')
        self.choose_dir_btn.clicked.connect(self._on_choose_dir)
        self.open_dir_btn = PushButton(text='打开')
        self.open_dir_btn.clicked.connect(self._on_open_dir)
        self.reset_dir_btn = PushButton(text='用默认位置')
        self.reset_dir_btn.clicked.connect(self._on_reset_dir)
        self.backup_dir_card = MultiPushSettingCard(
            icon=FluentIcon.FOLDER, title='备份位置', content='',
            btn_list=[self.choose_dir_btn, self.open_dir_btn, self.reset_dir_btn],
        )
        backup_group.addSettingCard(self.backup_dir_card)

        self.keep_count_card = SpinBoxSettingCard(
            icon=FluentIcon.DELETE, title='最多保留几份', content='超过就自动删掉最旧的',
            minimum=1, maximum=200,
        )
        backup_group.addSettingCard(self.keep_count_card)

        self.auto_startup_card = SwitchSettingCard(
            icon=FluentIcon.POWER_BUTTON, title='打开程序时自动备份',
            content='和跑一条龙时的自动备份合计一天最多一次。跑一条龙时要不要备份，看一条龙列表里有没有勾选「配置备份」',
        )
        backup_group.addSettingCard(self.auto_startup_card)

        self.include_plugin_data_card = SwitchSettingCard(
            icon=FluentIcon.DOCUMENT, title='备份插件数据', content='plugin_data 文件夹：其他插件保存的数据',
        )
        backup_group.addSettingCard(self.include_plugin_data_card)

        self.include_dev_plugins_card = SwitchSettingCard(
            icon=FluentIcon.CODE, title='备份开发版插件', content='plugins/.dev 文件夹：自己开发中的插件代码（含 .git）',
        )
        backup_group.addSettingCard(self.include_dev_plugins_card)

        restore_group = SettingCardGroup('恢复')
        content.add_widget(restore_group)

        self.restore_plugin_data_card = SwitchSettingCard(
            icon=FluentIcon.DOCUMENT, title='同时恢复插件数据',
            content='备份里有哪个插件的数据，就把那个插件的数据整个换回备份时的样子',
        )
        restore_group.addSettingCard(self.restore_plugin_data_card)

        self.restore_dev_plugins_card = SwitchSettingCard(
            icon=FluentIcon.CODE, title='同时恢复开发版插件',
            content='会把开发版插件的代码整个换回备份时的样子，没提交的改动会丢（恢复前备份里还有）',
        )
        restore_group.addSettingCard(self.restore_dev_plugins_card)

        self.relaunch_card = SwitchSettingCard(
            icon=FluentIcon.SYNC, title='恢复完自动重新打开一条龙',
        )
        restore_group.addSettingCard(self.relaunch_card)

        # 列表长度会变，直接放在页面上，不放进 SettingCardGroup
        content.add_widget(SettingCardGroup('备份列表（最新的在最上面）'))
        self.list_column = Column(spacing=4)
        content.add_widget(self.list_column)

        content.add_stretch(1)
        return content

    def on_interface_shown(self) -> None:
        super().on_interface_shown()
        settings = self.service.settings
        self.keep_count_card.init_with_adapter(get_prop_adapter(settings, 'keep_count'))
        self.auto_startup_card.init_with_adapter(get_prop_adapter(settings, 'auto_backup_on_startup'))
        self.include_plugin_data_card.init_with_adapter(get_prop_adapter(settings, 'include_plugin_data'))
        self.include_dev_plugins_card.init_with_adapter(get_prop_adapter(settings, 'include_dev_plugins'))
        self.restore_plugin_data_card.init_with_adapter(get_prop_adapter(settings, 'restore_plugin_data'))
        self.restore_dev_plugins_card.init_with_adapter(get_prop_adapter(settings, 'restore_dev_plugins'))
        self.relaunch_card.init_with_adapter(get_prop_adapter(settings, 'relaunch_after_restore'))
        self._refresh()

    def _refresh(self) -> None:
        """刷新备份位置、备份列表和上次恢复结果。"""
        self._update_restore_result()
        self._update_backup_dir()
        self._update_backup_list()

    def _update_restore_result(self) -> None:
        result = self.service.read_last_restore_result()
        if result is None:
            self.restore_result_card.setVisible(False)
            return
        state = '成功' if result.get('ok') else '失败'
        finished = str(result.get('finished_at', '')).replace('T', ' ')
        self.restore_result_card.setTitle(f'上次恢复：{state}（{finished}）')
        self.restore_result_card.setContent(str(result.get('message', '')))
        self.restore_result_card.setVisible(True)

    def _update_backup_dir(self) -> None:
        backup_dir = self.service.backup_dir
        suffix = '（默认位置）' if not self.service.settings.backup_dir.strip() else ''
        self.backup_dir_card.setContent(f'{backup_dir}{suffix}')

    def _update_backup_list(self) -> None:
        self.list_column.clear_widgets()
        backups = self.service.list_backups()
        if backups:
            latest = backups[0]
            self.backup_now_card.setContent(f'最近一次：{latest.time_text}（{latest.kind_label}），共 {len(backups)} 份')
        else:
            self.backup_now_card.setContent('还没有备份')
            empty = PushSettingCard(icon=FluentIcon.INFO, title='还没有备份', content='点上面的「立即备份」做第一份', text='立即备份')
            empty.clicked.connect(self._on_backup_now)
            self.list_column.add_widget(empty)
            return

        for info in backups:
            restore_btn = PushButton(text='恢复')
            restore_btn.clicked.connect(lambda _=False, i=info: self._on_restore_clicked(i))
            card = MultiPushSettingCard(
                icon=FluentIcon.FOLDER,
                title=f'{info.time_text}  {info.kind_label}',
                content=f'{backup_core.format_size(info.size)}  ·  {info.path.name}',
                btn_list=[restore_btn],
            )
            self.list_column.add_widget(card)

    # ---------------- 备份 ----------------

    def _on_backup_now(self) -> None:
        if self._backup_running:
            return
        self._backup_running = True
        self.backup_now_card.button.setEnabled(False)
        self.backup_now_card.setContent('正在备份……')
        threading.Thread(target=self._backup_in_thread, name='config_backup_manual', daemon=True).start()

    def _backup_in_thread(self) -> None:
        try:
            result = self.service.make_backup(KIND_MANUAL)
            message = f'已备份 {result.file_count} 个文件：{result.info.path.name}'
            if result.skipped:
                message += f'（{len(result.skipped)} 个文件读不了，已跳过）'
            self._signals.backup_done.emit(True, message)
        except Exception as e:
            log.error('[配置备份] 手动备份失败', exc_info=True)
            self._signals.backup_done.emit(False, str(e))

    def _on_backup_done(self, ok: bool, message: str) -> None:
        self._backup_running = False
        self.backup_now_card.button.setEnabled(True)
        if ok:
            self._show_info(True, '备份完成', message)
        else:
            self._show_info(False, '备份失败', message)
        self._update_backup_list()

    def _on_choose_dir(self) -> None:
        current = str(self.service.backup_dir)
        new_dir = QFileDialog.getExistingDirectory(self, '选择备份放在哪个文件夹', current)
        if not new_dir:
            return
        self.service.settings.backup_dir = str(Path(new_dir))
        self._update_backup_dir()
        self._update_backup_list()

    def _on_open_dir(self) -> None:
        backup_dir = self.service.backup_dir
        backup_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(backup_dir))

    def _on_reset_dir(self) -> None:
        self.service.settings.backup_dir = ''
        self._update_backup_dir()
        self._update_backup_list()

    def _on_clear_restore_result(self) -> None:
        self.service.clear_last_restore_result()
        self._update_restore_result()

    # ---------------- 恢复 ----------------

    def _on_restore_clicked(self, info: BackupInfo) -> None:
        reason = self.service.check_can_restore(self.ctx)
        if reason is not None:
            self._show_info(False, '现在不能恢复', reason)
            return

        settings = self.service.settings
        extra: list[str] = []
        if settings.restore_plugin_data:
            extra.append('插件数据')
        if settings.restore_dev_plugins:
            extra.append('开发版插件')
        scope = '设置' + ('、' + '、'.join(extra) if extra else '')
        last_step = '自动重新打开一条龙。' if settings.relaunch_after_restore else '不会自动打开，需要你自己再打开一条龙。'
        content = (
            f'要恢复的备份：{info.time_text}（{info.kind_label}）\n'
            f'恢复的内容：{scope}\n\n'
            '接下来会：\n'
            '1. 先把现在的设置再备份一份（「恢复前」备份），后悔了可以用它恢复回来；\n'
            '2. 关闭一条龙；\n'
            '3. 等一条龙完全退出后，换上这份备份里的内容；\n'
            f'4. {last_step}'
        )
        box = MessageBox('恢复这份备份？', content, self.window())
        box.yesButton.setText('恢复并关闭一条龙')
        box.cancelButton.setText('取消')
        if not box.exec():
            return

        try:
            self.service.start_restore(info.path, relaunch=settings.relaunch_after_restore)
        except Exception as e:
            log.error('[配置备份] 发起恢复失败', exc_info=True)
            self._show_info(False, '恢复没有开始', f'{e}。所有文件都没动。')
            return

        log.info('[配置备份] 关闭一条龙，等待恢复小脚本换文件')
        self.window().close()

    def _show_info(self, ok: bool, title: str, content: str) -> None:
        show = InfoBar.success if ok else InfoBar.error
        show(
            title=title,
            content=content,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=5000 if ok else 10000,
            parent=self,
        )
