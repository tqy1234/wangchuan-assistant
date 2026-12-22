"""Native workbench layout. Widgets/styles only; capture and I/O live in the controller."""
from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont, ttk

from .pages import LABELS

COLORS = dict(bg="#f2f5fa", paper="#ffffff", ink="#18273f", muted="#5e6f89",
              accent="#344cb4", selected="#e7edfb", line="#dce3ed", teal="#16717b", amber="#895619")


def setup_style(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    installed = set(tkfont.families(root))
    family = next((f for f in ('Microsoft YaHei UI', 'Microsoft YaHei', 'Noto Sans CJK SC',
                               'PingFang SC', 'Segoe UI') if f in installed),
                  tkfont.nametofont('TkDefaultFont', root=root).actual('family'))
    for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont', 'TkIconFont'):
        tkfont.nametofont(name, root=root).configure(family=family, size=10)
    root.configure(background=COLORS['bg'])
    style.configure('.', font=(family, 10), foreground=COLORS['ink'])
    style.configure('TFrame', background=COLORS['bg'])
    style.configure('Paper.TFrame', background=COLORS['paper'])
    style.configure('TLabel', background=COLORS['bg'], foreground=COLORS['ink'])
    style.configure('Paper.TLabel', background=COLORS['paper'])
    style.configure('Muted.TLabel', foreground=COLORS['muted'])
    style.configure('Note.TLabel', background=COLORS['paper'], foreground=COLORS['muted'])
    style.configure('Title.TLabel', font=(family, 21, 'bold'))
    style.configure('Section.TLabel', background=COLORS['paper'], font=(family, 12, 'bold'))
    style.configure('Brand.TLabel', background=COLORS['paper'], font=(family, 18, 'bold'), foreground=COLORS['accent'])
    style.configure('TButton', padding=(13, 8), background=COLORS['paper'], bordercolor=COLORS['line'],
                    lightcolor=COLORS['paper'], darkcolor=COLORS['line'], borderwidth=1, relief='solid')
    style.map('TButton', background=[('active', COLORS['selected'])], foreground=[('disabled', '#8993a5')])
    style.configure('Primary.TButton', background=COLORS['accent'], foreground='white', borderwidth=0)
    style.map('Primary.TButton', background=[('disabled', '#c8cfdf'), ('active', '#293e98')],
              foreground=[('disabled', '#69748a'), ('!disabled', 'white')])
    style.configure('Nav.TButton', anchor='w', padding=(16, 8), borderwidth=0, background=COLORS['paper'])
    style.map('Nav.TButton', background=[('pressed', COLORS['selected']), ('active', '#f0f4fb')])
    style.configure('Selected.Nav.TButton', background=COLORS['selected'], foreground=COLORS['accent'])
    style.configure('TCombobox', padding=7, fieldbackground='white', background=COLORS['paper'])
    style.map('TCombobox', fieldbackground=[('readonly', COLORS['paper'])],
              selectbackground=[('readonly', COLORS['selected'])], selectforeground=[('readonly', COLORS['ink'])])
    style.configure('TEntry', padding=7, fieldbackground='white')
    style.configure('TCheckbutton', background=COLORS['paper'], padding=5)
    style.configure('Treeview', rowheight=38, background='white', fieldbackground='white', borderwidth=0)
    style.configure('Treeview.Heading', padding=10, background='#eef2f8', font=(family, 10, 'bold'))
    style.map('Treeview', background=[('selected', COLORS['selected'])], foreground=[('selected', COLORS['ink'])])
    return style


class ScrollPage(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, background=COLORS['bg'], highlightthickness=0, borderwidth=0)
        bar = ttk.Scrollbar(self, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=bar.set)
        self.canvas.pack(side='left', fill='both', expand=True)
        bar.pack(side='right', fill='y')
        self.body = ttk.Frame(self.canvas, padding=(26, 22, 26, 28))
        self.window = self.canvas.create_window((0, 0), window=self.body, anchor='nw')
        self.body.bind('<Configure>', lambda e: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<Configure>', lambda e: self.canvas.itemconfigure(self.window, width=e.width))

    def wheel(self, event):
        # Embedded lists and text areas own their scrolling.
        if self.winfo_ismapped() and event.widget.winfo_class() not in ('Treeview', 'TCombobox', 'Text'):
            delta = -1 if getattr(event, 'num', 0) == 4 else 1 if getattr(event, 'num', 0) == 5 else (-1 if event.delta > 0 else 1)
            self.canvas.yview_scroll(delta * 3, 'units')


class CollectorView:
    NAV = [('capture', '采集 · 连续 BP'), ('replay', '本地复盘'), ('transfer', '回传分析'),
           ('calibration', '页面校准'), ('settings', '设置与空间')]

    def __init__(self, root, *, keyframes, replay_enabled, data_directory, config, release_enabled,
                 research_enabled=False):
        self.root = root
        self.NAV = list(type(self).NAV)
        if research_enabled:
            self.NAV.insert(0, ('coach', 'BP 教练'))
            self.NAV += [('knowledge', '知识与分析'), ('feedback', '反馈实验')]
        setup_style(root)
        root.title('忘川对局簿 · ' + ('关键帧与本地复盘' if keyframes else '兼容采集模式'))
        width = min(1120, max(920, root.winfo_screenwidth() - 60))
        height = min(760, max(620, root.winfo_screenheight() - 100))
        root.geometry(f'{width}x{height}')
        root.minsize(920, 620)
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)
        self.buttons = {}
        self.nav = {}
        self.coach_visibility = None
        self.pages = {}
        self.notice = tk.StringVar(value='先启动 MuMu，再发现设备。无需配对 Mac 即可开始本地采集。')
        self.capture_status = tk.StringVar(value='尚未开始采集')
        self.role_cloud = tk.StringVar()
        self.role_status = tk.StringVar(value='当前角色  未选择')
        self.status_short = tk.StringVar(value='等待设备')
        self.sync_status = tk.StringVar(value='局域网未配对，BP 云同步单独设置。')
        self.template_status = tk.StringVar()
        self.space_warning = tk.StringVar()
        self.space_status = tk.StringVar(value='正在读取本地空间…')
        self.capture_summary = tk.StringVar(value='开始后，关键帧会逐步形成候选报告。')
        self.server = tk.StringVar(value=config.get('server', ''))
        self.code = tk.StringVar()
        self.release = tk.BooleanVar(value=release_enabled)
        self.data_directory = str(data_directory)

        sidebar = ttk.Frame(root, style='Paper.TFrame', padding=(16, 27, 16, 18), width=205)
        sidebar.grid(row=0, column=0, sticky='nsew')
        sidebar.grid_propagate(False)
        ttk.Label(sidebar, text='忘川对局簿', style='Brand.TLabel').pack(anchor='w', padx=8)
        ttk.Label(sidebar, text='本地采集 · 证据复盘', style='Note.TLabel').pack(anchor='w', padx=8, pady=(7, 25))
        for key, label in self.NAV:
            button = ttk.Button(sidebar, text=label, style='Nav.TButton', command=lambda k=key: self.show(k))
            button.pack(fill='x', pady=3)
            self.nav[key] = button
        ttk.Label(sidebar, textvariable=self.role_status, style='Section.TLabel', wraplength=155).pack(side='bottom', anchor='w', padx=8)

        workspace = ttk.Frame(root)
        workspace.grid(row=0, column=1, sticky='nsew')
        workspace.columnconfigure(0, weight=1)
        workspace.rowconfigure(1, weight=1)
        top = ttk.Frame(workspace, style='Paper.TFrame', padding=(26, 14))
        top.grid(row=0, column=0, sticky='ew')
        ttk.Label(top, textvariable=self.status_short, style='Section.TLabel').pack(side='left')
        ttk.Label(top, textvariable=self.space_warning, style='Note.TLabel',
                  foreground=COLORS['amber']).pack(side='left', padx=10)
        self.buttons['stop-top'] = ttk.Button(top, text='停止采集', state='disabled')
        self.buttons['stop-top'].pack(side='right', padx=(12, 0))
        self.capture_mode = ttk.Label(top, text='关键帧模式' if keyframes else '旧变化帧策略', style='Note.TLabel')
        self.capture_mode.pack(side='right')
        self.stack = ttk.Frame(workspace)
        self.stack.grid(row=1, column=0, sticky='nsew')
        self.stack.rowconfigure(0, weight=1)
        self.stack.columnconfigure(0, weight=1)
        for key, title in self.NAV:
            page = ScrollPage(self.stack)
            page.grid(row=0, column=0, sticky='nsew')
            heading = ttk.Frame(page.body)
            heading.pack(fill='x', pady=(0, 6))
            ttk.Label(heading, text=title, style='Title.TLabel').pack(side='left')
            if key in ('coach', 'capture', 'replay'):
                action, label = {'coach': ('six-practice', '六选五练习'),
                                 'capture': ('capture-weekly', '本周复盘'),
                                 'replay': ('weekly', '本周复盘')}[key]
                self.buttons[action] = ttk.Button(heading, text=label)
                self.buttons[action].pack(side='right')
            self.pages[key] = page
        footer = ttk.Frame(workspace, style='Paper.TFrame', padding=(22, 11))
        footer.grid(row=2, column=0, sticky='ew')
        ttk.Label(footer, textvariable=self.notice, style='Note.TLabel', wraplength=700).pack(anchor='w')
        self._capture(keyframes)
        self._replay(replay_enabled)
        self._transfer(replay_enabled)
        self._calibration()
        self._settings(keyframes)
        if research_enabled:
            self.research_host = self.pages['knowledge'].body
            self.feedback_host = self.pages['feedback'].body
            self.notice.set('BP 教练可离线体验虚构示例。采集实战截图时再启动 MuMu。')
            self.status_short.set('可离线复盘')
        self.show(self.NAV[0][0])
        root.bind('<MouseWheel>', self.wheel)
        root.bind('<Button-4>', self.wheel)
        root.bind('<Button-5>', self.wheel)

    def show_storage(self, usage, budget):
        def size(count):
            if count is None:
                return '未知'
            if count >= 1024**3:
                return f'{count / 1024**3:.2f} GiB'
            return f'{count / 1024**2:.1f} MiB' if count >= 1024**2 else f'{count / 1024:.1f} KiB'

        warnings = []
        if usage['free'] is not None and usage['free'] < 1024**3:
            warnings.append('磁盘空间不足 1 GiB')
        if usage['warning']:
            warnings.append('PNG 已达 80% 预警线')
        self.space_warning.set(' · '.join(warnings))
        self.space_status.set(
            f"数据目录共用 {size(usage['total'])}，磁盘可用 {size(usage['free'])}\n"
            f"PNG 预算已用 {size(usage['images'])} / {budget / 1024**3:g} GiB（含暂存）\n"
            f"正式 PNG · 仅本机 {size(usage['local'])}，待传 {size(usage['pending'])}，已回传保留 {size(usage['retained'])}，"
            f"暂存及其他 {size(usage['staged'])}\n"
            f"预览 {size(usage['previews'])}，数据库及 WAL {size(usage['database'])}，"
            f"诊断 {size(usage['diagnostics'])}\n"
            f"本目录导出 ZIP {size(usage['exports'])}，不含目录外的导出和归档。"
            + ('部分文件无法读取，统计不完整。' if usage['incomplete'] else ''))

    def wheel(self, event):
        self.pages[self.current].wheel(event)

    def show(self, key):
        if self.coach_visibility and (key == 'coach') != (self.current == 'coach'):
            self.coach_visibility(key == 'coach')
        self.current = key
        self.pages[key].tkraise()
        for name, button in self.nav.items():
            button.configure(style='Selected.Nav.TButton' if name == key else 'Nav.TButton')

    def intro(self, page, text):
        ttk.Label(page, text=text, style='Muted.TLabel', wraplength=640).pack(anchor='w', pady=(0, 18))

    def section(self, page, title):
        frame = ttk.Frame(page, style='Paper.TFrame', padding=20)
        frame.pack(fill='x', pady=(0, 15))
        ttk.Label(frame, text=title, style='Section.TLabel').pack(anchor='w', pady=(0, 12))
        return frame

    def note(self, parent, text=None, variable=None):
        label = ttk.Label(parent, text=text, textvariable=variable, style='Note.TLabel', wraplength=610)
        label.pack(anchor='w', fill='x', pady=(0, 9))
        return label

    def button(self, parent, key, text, primary=False):
        b = ttk.Button(parent, text=text, style='Primary.TButton' if primary else 'TButton')
        b.pack(side='left', padx=(0, 9))
        self.buttons[key] = b
        return b

    def _capture(self, keyframes):
        body = self.pages['capture'].body
        device = self.section(body, 'MuMu 采集 · 角色可选' if keyframes else '当前游戏角色')
        role_row = ttk.Frame(device, style='Paper.TFrame')
        role_row.pack(fill='x', pady=(0, 8))
        self.role_box = ttk.Combobox(role_row, state='readonly', width=26)
        self.role_box.pack(side='left', fill='x', expand=True, padx=(0, 10))
        self.button(role_row, 'role-add', '新增角色')
        self.role_box.set('请新增或选择游戏角色')
        row = ttk.Frame(device, style='Paper.TFrame')
        row.pack(fill='x')
        self.device_box = ttk.Combobox(row, state='readonly', width=35)
        self.device_box.set('请发现并选择 MuMu 设备')
        self.device_box.pack(side='left', fill='x', expand=True, padx=(0, 10))
        self.button(row, 'discover', '发现设备')
        action = ttk.Frame(device, style='Paper.TFrame')
        action.pack(fill='x', pady=(8, 0))
        self.button(action, 'start', '开始采集', primary=True)
        self.buttons['start'].configure(state='disabled')
        self.button(action, 'stop', '停止采集')
        if 'coach' in self.pages:
            self.button(action, 'example', '离线示例').configure(command=lambda: self.show('coach'))
        self.buttons['stop'].configure(state='disabled')
        ttk.Label(action, textvariable=self.role_cloud, style='Note.TLabel').pack(side='left', padx=5)
        self.clip_host = ttk.Frame(body)
        self.clip_host.pack(fill='x')
        current = self.section(body, '本次采集')
        self.note(current, variable=self.capture_summary)
        self.note(current, variable=self.capture_status)
        row = ttk.Frame(current, style='Paper.TFrame')
        row.pack(fill='x', pady=(7, 0))
        self.button(row, 'go-replay', '查看本地复盘')
        self.buttons['go-replay'].configure(command=lambda: self.show('replay'))
        self.button(row, 'go-calibration', '校准结算 / 历史页')
        self.buttons['go-calibration'].configure(command=lambda: self.show('calibration'))
        details = self.section(body, '保存策略')
        self.note(details, 'BP 保留末帧与有限变化候选；对决、结果、历史页择优暂存；战斗每个识别段保留首张。' if keyframes else '兼容模式：沿用原变化帧保留策略，unknown 也可能保存完整 PNG。')
        self.note(details, '当前页面提示只是候选，不能保证选满、胜负或局边界。结算和历史页仍需本机校准；未识别的潜在关键页可能漏采。')

    def _replay(self, enabled):
        body = self.pages['replay'].body
        self.intro(body, '选择会话，查看关键帧、候选分局与缺项。详细报告将在本机浏览器打开。')
        self.replay_host = self.section(body, '会话记录')
        if not enabled:
            self.note(self.replay_host, '兼容模式未启用本地报告；使用新版默认模式或 --legacy --replay 启动。')

    def _transfer(self, replay_enabled):
        body = self.pages['transfer'].body
        self.intro(body, '把其他测试机的数据带回来：查看和分析用报告包，导入 Mac 主库用采集包。两种 ZIP 不能混用。')
        self.clip_transfer_host = ttk.Frame(body)
        self.clip_transfer_host.pack(fill='x')
        report = self.section(body, '报告包 · 发回复盘与分析')
        self.note(report, '包含 HTML、Markdown、JSON、分析上下文和引用图片。可通过你选择的文件传输方式发回；解压后直接看图，或把必要内容交给大模型分析。不是自动分析结论。')
        self.report_export_hint = tk.StringVar(value='先到“本地复盘”选择一个会话。')
        self.note(report, variable=self.report_export_hint)
        row = ttk.Frame(report, style='Paper.TFrame'); row.pack(fill='x')
        self.button(row, 'report-export', '导出报告包', primary=True)
        if not replay_enabled:
            self.buttons['report-export'].configure(state='disabled')
        self.button(row, 'choose-report', '选择复盘会话')
        self.buttons['choose-report'].configure(command=lambda: self.show('replay'))
        capture = self.section(body, '采集包 · 导入 Mac 主库')
        self.note(capture, '停止采集后导出。Mac 主站打开“Windows 接入”，选择“校验并导入采集包”；导入的是原图与观察记录，不会自动确认阵容、胜负或完整对局。')
        self.session_box = ttk.Combobox(capture, state='readonly', width=50)
        self.session_box.pack(fill='x', pady=(0, 12))
        row = ttk.Frame(capture, style='Paper.TFrame'); row.pack(fill='x')
        self.button(row, 'capture-export', '导出采集包')
        self.button(row, 'capture-claim', '认领旧局').configure(state='disabled')
        self.note(capture, '中断会话只代表已取得的素材；如果旧图片已清理，不能完整导出。')
        network = self.section(body, '局域网自动回传 · 可选')
        self.note(network, '同一局域网或私有组网时，配对后可以后台上传原图。异地测试无需搭服务器，先导出文件带回即可。Mac 不会自动接收本地复盘库、笔记或模型分析。')
        self.note(network, variable=self.sync_status)
        row = ttk.Frame(network, style='Paper.TFrame'); row.pack(fill='x')
        self.button(row, 'go-settings', '设置 Mac 配对')
        self.buttons['go-settings'].configure(command=lambda: self.show('settings'))
        self.button(row, 'retry-sync', '重试同步')
        self.note(body, '分享前确认截图中的玩家信息范围。不要发送 config.json、配对令牌或完整数据库。')

    def _calibration(self):
        body = self.pages['calibration'].body
        self.intro(body, '让设备上的页面模板与实际游戏画面一致。首次优先校准结算页和历史页。')
        card = self.section(body, '选择要校准的页面')
        self.page_box = ttk.Combobox(card, state='readonly', width=22, values=list(LABELS.values()))
        self.page_box.current(list(LABELS).index('result'))
        self.page_box.pack(anchor='w', pady=(0, 15))
        row = ttk.Frame(card, style='Paper.TFrame'); row.pack(fill='x')
        self.button(row, 'calibrate-screen', '用当前画面校准', primary=True)
        self.button(row, 'calibrate-file', '选择 PNG 校准')
        self.button(row, 'clear-template', '清除本机校准')
        self.note(card, '先到“采集”发现并选择设备，再让模拟器停留在目标页面。用当前画面校准只读取截图，不操作游戏。')
        status = self.section(body, '当前模板覆盖')
        self.note(status, variable=self.template_status)
        self.note(status, 'BP 使用分类栏，战斗使用按钮与行动条，对决使用清晰完整画面；模板命中不代表人物或胜负已识别。清除结算/历史模板后可能没有默认覆盖。')

    def _settings(self, keyframes):
        body = self.pages['settings'].body
        space = self.section(body, '本地数据与空间')
        entry = ttk.Entry(space)
        entry.insert(0, self.data_directory); entry.configure(state='readonly')
        entry.pack(fill='x', pady=(0, 12))
        self.note(space, variable=self.space_status)
        self.note(space, 'PNG 达到预算的 80% 时提醒。关键帧模式下，下一张截图若会超限，采集将停止。请先备份并验证原图。')
        row = ttk.Frame(space, style='Paper.TFrame'); row.pack(fill='x', pady=(0, 12))
        self.button(row, 'open-data', '打开数据文件夹')
        if keyframes:
            self.note(space, '关键帧模式保留本地报告来源，不因 Mac 收到图片而自动删除；新旧程序的数据目录分开。')
        else:
            self.retention_box = ttk.Checkbutton(space, variable=self.release,
                text='容量不足时清理已回传且未被报告引用的旧截图')
            self.retention_box.pack(anchor='w')
        self.intro(body, '本机试用不上传。需要回传时请在采集页选择已登记角色，再手动配对 Mac 或开启连续 BP 同步。')
        pair = self.section(body, 'Mac 接收端')
        self.note(pair, '可信局域网或私有组网地址，例如 http://192.168.1.10:8766。配对码由 Mac“Windows 接入”生成，六位数字、5分钟有效。')
        self.server_entry = ttk.Entry(pair, textvariable=self.server)
        self.server_entry.pack(fill='x', pady=(0, 12))
        row = ttk.Frame(pair, style='Paper.TFrame'); row.pack(fill='x')
        ttk.Label(row, text='六位配对码', style='Paper.TLabel').pack(side='left', padx=(0, 10))
        self.code_entry = ttk.Entry(row, textvariable=self.code, width=10)
        self.code_entry.pack(side='left', padx=(0, 12))
        self.button(row, 'pair', '配对', primary=True)
        limits = self.section(body, '当前版本能力')
        self.note(limits, '可用：关键帧采集、候选局浏览、本地报告、报告包和采集包导出。\n研究入口启用时，可导入已审核记录、审核文本知识并选择离线或自配模型分析。\n仍需人工核对：Windows 中文OCR、完整阵容 / 胜负识别及可靠退出局拆分。')
