"""Native research panel; workspace calls run through the host's job wrapper.

Workers post results to a private queue. Only the Tk poll touches widgets.
The owner waits for host jobs before closing the workspace.
"""
from __future__ import annotations

from pathlib import Path
import queue
import tkinter as tk
from tkinter import filedialog, ttk
import webbrowser

from .field_review_gui import FieldReviewForm


LABELS = {
    'pending': '待审核', 'approved': '已批准', 'rejected': '已拒绝',
    'proposed': '待评估', 'evaluated': '已评估', 'active': '已激活',
    'inactive': '未激活', 'rolled_back': '已回滚', 'unknown': '未知',
    'tool_unavailable': 'tool_unavailable（未连接文字读取工具）',
    'metadata_only': '仅元数据', 'restricted': '读取受限', 'error': '失败',
    'success': '完成', 'partial_success': '部分完成', 'unmeasured': '未测量',
    'measured': '已统计', 'useful': '有用', 'wrong': '有误', 'insufficient': '信息不足',
    'data_quality': '数据质量', 'review_process': '审核流程',
    'case_id': '案例', 'match_id': '对局', 'batch_id': '批次', 'revision': '版本',
    'source_revision': '来源版本', 'source_quality': '来源质量', 'result': '结果',
    'mode': '模式', 'missing': '待补项', 'warnings': '注意事项', 'limitations': '局限',
    'claims': '分析解释', 'text': '内容', 'record_key': '记录',
    'evidence_frame_ids': '截图引用', 'knowledge_fact_ids': '知识引用',
    'knowledge_version': '知识快照', 'source_report_revision': '报告版本',
    'context_sha256': '上下文指纹', 'status': '状态', 'source_url': '来源链接',
    'source_title': '来源标题', 'summary': '摘要', 'conditions': '适用条件',
    'game_version': '游戏版本', 'reviews': '审核历史', 'reviewer': '审核人',
    'approve': '批准', 'created_at': '记录时间', 'kind': '类型', 'opinion': '观点',
    'mechanic': '机制', 'policy_id': '假设编号', 'category': '类别',
    'hypothesis': '假设', 'evaluation': '评估', 'round': '轮次', 'case_count': '案例数',
    'policy_effect': '流程效果', 'win_rate': '胜率', 'causality': '因果关系',
    'system_advice': '历史系统建议', 'reason': '原因', 'applied_to_cases': '写入案例',
    'applied_to_knowledge': '写入知识', 'applied_to_records': '写入对局',
    'session_opponent_isolation': '会话与对手隔离', 'confirmed': '已确认',
    'lineup': '阵容', 'bans': '禁用', 'picks': '选取', 'evidence': '证据',
    'boundary_status': '局边界', 'lifecycle': '局生命周期', 'page_coverage': '页面覆盖',
    'our': '我方', 'opponent': '对方', 'feedback_id': '反馈编号',
    'total': '总数', 'created': '新增', 'updated': '更新', 'unchanged': '未变',
}


def readable(value, depth=0):
    """Render structured results as labeled text rather than a JSON dump."""
    pad = '  ' * depth
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            name = LABELS.get(key, key)
            if isinstance(item, (dict, list)) and item:
                lines.append(f'{pad}{name}：')
                lines.append(readable(item, depth + 1))
            else:
                lines.append(f'{pad}{name}：{readable(item)}')
        return '\n'.join(lines) or '无'
    if isinstance(value, list):
        return '\n'.join(f'{pad}• {readable(item, depth + 1).lstrip()}' for item in value) or '无'
    if value is None:
        return '无 / 未知'
    if isinstance(value, bool):
        return '是' if value else '否'
    return LABELS.get(str(value), str(value))


class ResearchPanel:
    def __init__(self, root, knowledge_host, feedback_host, workspace, job, notice):
        self.root, self.workspace, self.job, self.notice = root, workspace, job, notice
        self.results = queue.Queue()
        self.closed = self.busy = False
        self.serial = 0
        self.buttons, self.inputs = {}, []
        self.snapshot = {}
        self.case_id = None
        self.detail = None
        self.source_rows, self.case_rows = [], []
        self.reviewer = tk.StringVar(root, value='local-user')
        self.mode = tk.StringVar(root, value='target')
        self.version = tk.StringVar(root, value='unknown')
        self.analysis_version = tk.StringVar(root, value='unknown')
        self.conditions = tk.StringVar(root)
        self.title, self.url = tk.StringVar(root), tk.StringVar(root)
        self.endpoint, self.model, self.api_key = (tk.StringVar(root) for _ in range(3))
        self.state = tk.StringVar(root, value='正在读取研究工作区…')
        self.active = tk.StringVar(root, value='未激活流程假设')
        self.selected_label = tk.StringVar(root, value='先选择一个案例。')
        self._knowledge(knowledge_host)
        self._feedback(feedback_host)
        self._poll_id = root.after(80, self.poll)
        self.refresh()

    def section(self, parent, title, note=''):
        frame = ttk.Frame(parent, style='Paper.TFrame', padding=18)
        frame.pack(fill='x', pady=(8, 12))
        ttk.Label(frame, text=title, style='Section.TLabel').pack(anchor='w', pady=(0, 9))
        if note:
            ttk.Label(frame, text=note, style='Note.TLabel', wraplength=610).pack(anchor='w', fill='x', pady=(0, 9))
        return frame

    def row(self, parent):
        row = ttk.Frame(parent, style='Paper.TFrame')
        row.pack(fill='x', pady=(4, 8))
        return row

    def field(self, parent, label, variable, *, secret=False):
        row = self.row(parent)
        ttk.Label(row, text=label, style='Paper.TLabel', width=13).pack(side='left')
        entry = ttk.Entry(row, textvariable=variable, show='•' if secret else '')
        entry.pack(side='left', fill='x', expand=True)
        self.inputs.append(entry)
        return entry

    def button(self, row, key, label, command):
        button = ttk.Button(row, text=label, command=command)
        button.pack(side='left', padx=(0, 8))
        self.buttons[key] = button
        return button

    def text(self, parent, height=6, editable=False):
        row = self.row(parent)
        text = tk.Text(row, height=height, width=35, wrap='word', relief='flat',
                       background='#f5f7fb', foreground='#18273f', padx=10, pady=10,
                       font='TkTextFont', exportselection=False)
        bar = ttk.Scrollbar(row, command=text.yview)
        text.configure(yscrollcommand=bar.set)
        text.pack(side='left', fill='both', expand=True)
        bar.pack(side='right', fill='y')
        if editable:
            self.inputs.append(text)
        else:
            text.configure(state='disabled')
        return text

    @staticmethod
    def put(text, value):
        text.configure(state='normal')
        text.delete('1.0', 'end')
        text.insert('1.0', value)
        text.configure(state='disabled')

    def table(self, parent, columns, height=4):
        row = self.row(parent)
        tree = ttk.Treeview(row, columns=[key for key, _ in columns], show='headings',
                            height=height, selectmode='browse')
        for key, title in columns:
            tree.heading(key, text=title)
            tree.column(key, width=140, minwidth=70, stretch=True)
        bar = ttk.Scrollbar(row, command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        tree.pack(side='left', fill='x', expand=True)
        bar.pack(side='right', fill='y')
        self.inputs.append(tree)
        return tree

    def _knowledge(self, host):
        ttk.Label(host, text='先核对来源与事实，再阅读分析解释。所有新摘录都需要人工审核。',
                  style='Muted.TLabel', wraplength=630).pack(anchor='w', pady=(0, 10))
        top = self.row(host)
        self.button(top, 'refresh', '刷新研究数据', self.refresh)
        self.button(top, 'import-cases', '导入对局／采集记录 JSON', self.import_cases)
        ttk.Label(host, textvariable=self.state, style='Muted.TLabel', wraplength=620).pack(anchor='w')
        self.notebook = ttk.Notebook(host)
        self.notebook.pack(fill='both', expand=True, pady=10)
        source_host, review_host, self.case_tab, self.field_tab, tasks_host = [ttk.Frame(self.notebook) for _ in range(5)]
        for tab, name in ((source_host, '来源与材料'), (review_host, '知识审核'),
                          (self.case_tab, '案例分析'), (self.field_tab, '字段审核'), (tasks_host, '任务记录')):
            self.notebook.add(tab, text=name)
        source = self.section(source_host, '来源与原文',
            '默认未配置在线文字适配器。手动同步会报告 tool_unavailable 或来源未核验；可粘贴你有权使用的文字。')
        self.source_box = ttk.Combobox(source, state='readonly')
        self.source_box.pack(fill='x', pady=(0, 8))
        self.inputs.append(self.source_box)
        self.source_box.bind('<<ComboboxSelected>>', self.select_source)
        self.field(source, '原文标题', self.title)
        self.field(source, '原文链接', self.url)
        self.source_text = self.text(source, 5, editable=True)
        row = self.row(source)
        self.button(row, 'import-text', '导入文字为待审核项', self.import_text)
        self.button(row, 'sync', '手动同步所选来源', self.sync_source)
        review = self.section(review_host, '知识审核', '包含待审核、已批准和已拒绝项。已批准项仍可重新拒绝；观点不等于机制规则。')
        self.claim_tree = self.table(review, [('status', '审核状态'), ('summary', '摘录'), ('source', '来源')])
        self.claim_tree.bind('<<TreeviewSelect>>', self.select_claim)
        self.claim_text = self.text(review, 6)
        self.field(review, '审核人', self.reviewer)
        self.field(review, '适用模式', self.mode)
        self.field(review, '游戏版本', self.version)
        self.field(review, '适用条件', self.conditions)
        row = self.row(review)
        self.button(row, 'approve', '批准所选项', lambda: self.review(True))
        self.button(row, 'reject', '拒绝所选项', lambda: self.review(False))
        cases = self.section(self.case_tab, '历史案例 · 离线事实检查', '此页未按对战版本隔离。在线文本分析请使用 BP 教练。导入不会自动确认阵容、局界或图片。')
        self.case_tree = self.table(cases, [('match', '对局'), ('revision', '版本'), ('missing', '待补项数')])
        self.case_tree.bind('<<TreeviewSelect>>', self.select_case)
        row = self.row(cases)
        self.button(row, 'analyze', '离线检查案例', self.analyze)
        self.button(row, 'export', '保存案例 ZIP', self.export)
        self.button(row, 'model-options', '读图与历史设置', self.toggle_model_options)
        self.button(row, 'edit-fields', '审核案例字段', lambda: self.notebook.select(self.field_tab))
        self.model_options = ttk.Frame(cases, style='Paper.TFrame')
        self.field(self.model_options, '历史版本标签', self.analysis_version)
        self.field(self.model_options, '模型地址（可选）', self.endpoint)
        self.field(self.model_options, '模型名（可选）', self.model)
        self.key_entry = self.field(self.model_options, '密钥（仅当次）', self.api_key, secret=True)
        self.button(self.row(self.model_options), 'extract-fields', '生成对决读图提案', self.extract_fields)
        ttk.Label(self.model_options, text='此处模型只用于读图。生成读图提案会发送十张卡面的拼图至所填服务，需支持图像输入；只提议名单，不自动保存字段。密钥仅当次使用。',
                  style='Note.TLabel', wraplength=610).pack(anchor='w', pady=8)
        self.case_text = self.text(cases, 5)
        self.analysis_text = self.text(cases, 12)
        self.put(self.analysis_text, '历史分析未按对战版本隔离。在线文本分析请前往 BP 教练。')
        self.field_form = FieldReviewForm(self.field_tab, self.reviewer, self.save_fields,
            self.fill_field_proposal, self.choose_media, self.open_source_image)
        tasks = self.section(tasks_host, '研究任务记录')
        self.jobs_text = self.text(tasks, 4)

    def _feedback(self, host):
        ttk.Label(host, text='流程 / 数据质量假设；效果、胜率和因果关系未测量。',
                  style='Muted.TLabel', wraplength=620).pack(anchor='w', pady=(0, 10))
        feedback = self.section(host, '记录案例反馈', '反馈生成候选假设；评估只统计当前数据质量和隔离条件，不证明游戏策略有效。')
        self.feedback_case = ttk.Combobox(feedback, state='readonly')
        self.feedback_case.pack(fill='x', pady=(0, 8))
        self.inputs.append(self.feedback_case)
        self.feedback_case.bind('<<ComboboxSelected>>', self.select_feedback_case)
        ttk.Label(feedback, textvariable=self.selected_label, style='Note.TLabel', wraplength=610).pack(anchor='w')
        self.rating = ttk.Combobox(feedback, state='readonly', values=['有用', '有误', '信息不足'])
        self.rating.current(2)
        self.rating.pack(anchor='w', pady=8)
        self.inputs.append(self.rating)
        self.reason = self.text(feedback, 4, editable=True)
        row = self.row(feedback)
        self.button(row, 'feedback', '记录反馈并提出假设', self.add_feedback)
        policies = self.section(host, '候选假设与人工选择',
            '评估后，只有点击“激活所选假设”才会激活。激活用于复盘流程提示，不会把假设写成游戏知识。')
        ttk.Label(policies, textvariable=self.active, style='Note.TLabel', wraplength=610).pack(anchor='w')
        self.policy_tree = self.table(policies, [('status', '状态'), ('category', '假设类别'), ('text', '流程建议')])
        self.policy_tree.bind('<<TreeviewSelect>>', self.select_policy)
        self.policy_text = self.text(policies, 12)
        self.field(policies, '操作审核人', self.reviewer)
        row = self.row(policies)
        self.button(row, 'evaluate', '评估所选假设', self.evaluate)
        self.button(row, 'activate', '激活所选假设', self.activate)
        self.button(row, 'rollback', '回滚当前假设', self.rollback)
        history = self.section(host, '反馈记录')
        self.feedback_text = self.text(history, 6)

    def submit(self, label, operation, *, case_id=None):
        if self.closed or self.busy:
            return
        self.busy = True
        self.serial += 1
        self.state.set(f'{label}中…')
        self._buttons_state()
        selected = self.case_id if case_id is None else case_id
        def work():
            try:
                result = operation()
                snapshot = self.workspace.summary()
                detail = self.workspace.case_detail(selected) if selected else None
            except Exception:
                # Provider exceptions may carry authorization headers or request bodies.
                self.results.put(('error', label))
            else:
                self.results.put(('result', label, result, snapshot, selected, detail))
        self.job(f'research-{self.serial}', work)

    def refresh(self):
        self.submit('刷新研究数据', lambda: None)

    def poll(self):
        if self.closed:
            return
        try:
            while True:
                event = self.results.get_nowait()
                self.busy = False
                if event[0] == 'error':
                    text = f'{event[1]}未完成。请检查输入、所选记录和服务配置；已有数据保留，可刷新任务记录。'
                    self.state.set(text)
                    self.notice(text)
                else:
                    _, label, result, snapshot, selected, detail = event
                    self.render(snapshot)
                    if selected == self.case_id and detail is not None:
                        self.show_detail(detail)
                    text = f'{label}完成。'
                    if isinstance(result, dict) and 'status' in result:
                        text += readable(result['status'])
                    if isinstance(result, dict) and 'total' in result:
                        text += ' ' + '；'.join(f'{LABELS.get(k, k)} {v}' for k, v in result.items())
                    self.state.set(text)
                    self.notice(text)
                self._buttons_state()
        except queue.Empty:
            pass
        self._poll_id = self.root.after(80, self.poll)

    @staticmethod
    def selected(tree):
        selection = tree.selection()
        return selection[0] if selection else None

    @staticmethod
    def fill(tree, rows):
        prior = ResearchPanel.selected(tree)
        tree.delete(*tree.get_children())
        for key, values in rows:
            tree.insert('', 'end', iid=key, values=values)
        if prior and tree.exists(prior):
            tree.selection_set(prior)

    def render(self, snapshot):
        self.snapshot = snapshot
        old_source = self.source_id()
        self.source_rows = snapshot.get('sources', [])
        self.source_box['values'] = [f"{s['name']}（{'已核验' if s.get('verified') else '待核验'}）" for s in self.source_rows]
        if self.source_rows:
            self.source_box.current(next((i for i, s in enumerate(self.source_rows) if s['id'] == old_source), 0))
            if old_source is None:
                self.select_source()
        else:
            self.source_box.set('')
        self.fill(self.claim_tree, [(c['id'], (readable(c['status']), c.get('summary', c['text']), c.get('source_title', '')))
                                   for c in snapshot.get('claims', [])])
        self.case_rows = snapshot.get('cases', [])
        self.fill(self.case_tree, [(c['case_id'], (c['match_id'], c['revision'], len(c.get('missing', []))))
                                  for c in self.case_rows])
        self.feedback_case['values'] = [f"{c['match_id']} · v{c['revision']} · {c['case_id']}" for c in self.case_rows]
        if self.case_id and any(c['case_id'] == self.case_id for c in self.case_rows):
            self.case_tree.selection_set(self.case_id)
            self.feedback_case.current(next(i for i, c in enumerate(self.case_rows) if c['case_id'] == self.case_id))
        elif self.case_id:
            self.case_id, self.detail = None, None
            self.feedback_case.set('')
            self.selected_label.set('先选择一个案例。')
            self.put(self.case_text, '案例已不在当前列表中，请重新选择。')
            self.put(self.analysis_text, '无当前分析。')
        self.fill(self.policy_tree, [(p['id'], (readable(p['status']), readable(p.get('category')), p['text']))
                                    for p in snapshot.get('policies', [])])
        active = snapshot.get('active')
        self.active.set(f"当前激活：{active['id']}\n{active['text']}" if active else '未激活流程假设')
        self.select_claim()
        self.select_policy()
        self.put(self.feedback_text, readable(snapshot.get('feedback', [])))
        self.put(self.jobs_text, readable(snapshot.get('jobs', [])) or '尚无研究任务。')

    def source_id(self):
        index = self.source_box.current()
        return self.source_rows[index]['id'] if 0 <= index < len(self.source_rows) else None

    def select_source(self, _event=None):
        source = next((s for s in self.source_rows if s['id'] == self.source_id()), None)
        if source:
            self.url.set(source.get('url', ''))
            self.title.set(source.get('name', ''))

    def select_claim(self, _event=None):
        claim = next((c for c in self.snapshot.get('claims', []) if c['id'] == self.selected(self.claim_tree)), None)
        self.put(self.claim_text, readable({k: claim.get(k) for k in (
            'text', 'status', 'source_title', 'source_url', 'kind', 'mode', 'game_version', 'conditions', 'reviews')})
            if claim else '选择摘录，核对原文、来源和适用条件。')
        if claim:
            self.mode.set(claim.get('mode', 'target'))
            self.version.set(claim.get('game_version', 'unknown'))
            self.conditions.set(claim.get('conditions', ''))
        self._buttons_state()

    def select_case(self, _event=None):
        selected = self.selected(self.case_tree)
        if not selected or selected == self.case_id:
            return
        if self.busy or self.closed:
            if self.case_id and self.case_tree.exists(self.case_id):
                self.case_tree.selection_set(self.case_id)
            return
        self.case_id, self.detail = selected, None
        self.selected_label.set(f'当前案例：{selected}')
        self.feedback_case.current(next(i for i, c in enumerate(self.case_rows) if c['case_id'] == selected))
        self.put(self.case_text, '正在读取案例…')
        self.put(self.analysis_text, '正在读取当前分析…')
        self.submit('读取案例', lambda: None)

    def select_feedback_case(self, _event=None):
        if self.closed or self.busy:
            return
        index = self.feedback_case.current()
        if 0 <= index < len(self.case_rows):
            self.case_tree.selection_set(self.case_rows[index]['case_id'])
            self.select_case()

    def show_detail(self, detail):
        self.detail = detail
        self.field_form.load(detail)
        case, report = detail['case'], detail['report']
        overview = {k: case.get(k) for k in ('case_id', 'match_id', 'revision', 'source_revision', 'source_quality', 'missing')}
        self.put(self.case_text, readable(overview) + '\n\n已审核事实与证据\n' + readable(report.get('records', []))
                 + '\n\n报告局限\n' + readable(report.get('limitations', [])))
        analysis = detail.get('analysis')
        self.put(self.analysis_text, '历史分析 · 未按对战版本隔离，不用于当前推荐\n' + readable(analysis) if analysis else
                 '当前案例没有有效分析。可离线检查案例，在线文本分析请前往 BP 教练。')

    def select_policy(self, _event=None):
        policy = next((p for p in self.snapshot.get('policies', []) if p['id'] == self.selected(self.policy_tree)), None)
        self.put(self.policy_text, readable({k: policy.get(k) for k in (
            'id', 'text', 'status', 'category', 'hypothesis', 'knowledge_version', 'evaluation', 'limitations')})
            if policy else '选择候选假设查看评估。流程效果、胜率与因果关系未测量。')
        self._buttons_state()

    def _buttons_state(self):
        if not hasattr(self, 'policy_tree'):
            return
        policy = next((p for p in self.snapshot.get('policies', []) if p['id'] == self.selected(self.policy_tree)), None)
        allowed = {'approve': bool(self.selected(self.claim_tree)), 'reject': bool(self.selected(self.claim_tree)),
                   'analyze': bool(self.case_id), 'export': bool(self.case_id),
                   'edit-fields': bool(self.detail), 'extract-fields': bool(self.detail),
                   'feedback': bool(self.case_id and self.detail and self.detail.get('analysis')),
                   'sync': bool(self.source_id()), 'import-text': bool(self.source_id()),
                   'evaluate': bool(policy), 'activate': bool(policy and policy['status'] == 'evaluated'),
                   'rollback': bool(self.snapshot.get('active'))}
        for key, button in self.buttons.items():
            button.configure(state='normal' if not (self.closed or self.busy) and allowed.get(key, True) else 'disabled')
        self.field_form.set_busy(self.closed or self.busy or not self.detail)
        for combo in (self.source_box, self.feedback_case):
            combo.configure(state='disabled' if self.closed or self.busy else 'readonly')

    def import_cases(self):
        if self.closed or self.busy:
            return
        path = filedialog.askopenfilename(parent=self.root, title='选择已审核 match-records JSON 或解压后的 report.json', filetypes=[('对局 JSON', '*.json')])
        if path:
            self.notebook.select(self.case_tab)
            self.submit('导入案例', lambda: self.workspace.import_cases(Path(path)))

    def import_text(self):
        source, title, url = self.source_id(), self.title.get().strip(), self.url.get().strip()
        text = self.source_text.get('1.0', 'end-1c')
        if not source or not title or not url or not text.strip():
            self.notice('请选择来源并填写标题、链接和原文。')
            return
        self.submit('导入原文', lambda: self.workspace.import_text(source, title, url, text))

    def sync_source(self):
        source = self.source_id()
        if source:
            self.submit('同步来源', lambda: self.workspace.sync_source(source))

    def review(self, approve):
        claim = self.selected(self.claim_tree)
        args = (self.reviewer.get().strip(), self.mode.get().strip() or 'target',
                self.version.get().strip() or 'unknown', self.conditions.get().strip())
        if claim and self.require_reviewer(args[0]):
            self.submit('审核摘录', lambda: self.workspace.review(claim, approve, args[0],
                        mode=args[1], game_version=args[2], conditions=args[3]))

    def toggle_model_options(self):
        if self.model_options.winfo_manager():
            self.model_options.pack_forget()
        else:
            self.model_options.pack(fill='x', before=self.case_text.master)

    def analyze(self):
        if self.closed or self.busy or not self.case_id:
            return
        selected = self.case_id
        options = dict(endpoint='', model='', api_key='', game_version=self.analysis_version.get().strip() or 'unknown')
        self.api_key.set('')
        self.submit('分析案例', lambda: self.workspace.analyze_case(selected, **options))

    def choose_media(self):
        if not self.detail or self.busy:
            return
        folder = filedialog.askdirectory(parent=self.root, title='选择包含 media、evidence 或 images 的素材根目录')
        if folder:
            case_id = self.case_id
            self.submit('指定本机素材', lambda: self.workspace.set_media_root(case_id, folder))

    def open_source_image(self):
        if not self.detail or self.busy:
            return
        case_id = self.case_id
        def work():
            path = self.workspace.source_image_path(case_id)
            webbrowser.open(path.as_uri())
            return {'status':'success'}
        self.submit('打开对决原图', work)

    def extract_fields(self):
        if not self.detail or self.busy:
            return
        if not self.detail.get('media_configured'):
            self.notice('请先在“字段审核”选本机素材目录。')
            return
        if not self.endpoint.get().strip() or not self.model.get().strip():
            self.notice('请填写支持图像输入的兼容模型地址和模型名；不配置模型也可人工审核。')
            return
        case_id = self.case_id
        options = dict(endpoint=self.endpoint.get().strip(), model=self.model.get().strip(), api_key=self.api_key.get())
        self.api_key.set('')
        self.notebook.select(self.field_tab)
        self.submit('生成待核对读图提案', lambda: self.workspace.extract_case(case_id, **options))

    def fill_field_proposal(self):
        if not self.field_form.fill_proposal():
            self.notice('尚无有效读图提案；可人工输入或重新生成。')

    def save_fields(self):
        if not self.detail or self.busy:
            return
        reviewer = self.reviewer.get().strip()
        if not self.require_reviewer(reviewer):
            return
        case_id, revision = self.field_form.case_id, self.field_form.revision
        try:
            changes = self.field_form.values()
        except ValueError as exc:
            self.notice(str(exc))
            return
        if not changes:
            self.notice('没有要保存的字段改动。')
            return
        self.submit('保存人工字段审核', lambda: self.workspace.review_case(
            case_id, expected_revision=revision, changes=changes, reviewer=reviewer))

    def export(self):
        if self.closed or self.busy or not self.case_id:
            return
        selected = self.case_id
        path = filedialog.asksaveasfilename(parent=self.root, title='保存案例与分析 ZIP',
            initialfile=f'wangchuan-{selected[:18]}.zip', defaultextension='.zip', filetypes=[('案例 ZIP', '*.zip')])
        if path:
            self.submit('保存案例 ZIP', lambda: self.workspace.export_case(selected, Path(path)))

    def add_feedback(self):
        selected, reason = self.case_id, self.reason.get('1.0', 'end-1c').strip()
        rating = ('useful', 'wrong', 'insufficient')[max(0, self.rating.current())]
        if not selected or not self.detail or not self.detail.get('analysis'):
            self.notice('先分析所选案例，再记录反馈。')
            return
        if not reason:
            self.notice('请说明有用之处、错误或需要补充的数据。')
            return
        self.submit('记录反馈并提出假设', lambda: self.workspace.add_feedback(selected, rating, reason))

    def evaluate(self):
        policy = self.selected(self.policy_tree)
        if policy:
            self.submit('评估假设', lambda: self.workspace.evaluate(policy))

    def require_reviewer(self, reviewer):
        if not reviewer:
            self.notice('请填写审核人，默认可使用 local-user。')
            return False
        return True

    def activate(self):
        policy, reviewer = self.selected(self.policy_tree), self.reviewer.get().strip()
        if policy and self.require_reviewer(reviewer):
            self.submit('激活假设', lambda: self.workspace.activate(policy, reviewer))

    def rollback(self):
        reviewer = self.reviewer.get().strip()
        if self.require_reviewer(reviewer):
            self.submit('回滚假设', lambda: self.workspace.rollback(reviewer))

    def disable(self):
        self.closed = True
        self.api_key.set('')
        self.root.after_cancel(self._poll_id)
        self._buttons_state()
        for widget in self.inputs:
            if isinstance(widget, ttk.Treeview):
                widget.state(['disabled'])
            else:
                widget.configure(state='disabled')
