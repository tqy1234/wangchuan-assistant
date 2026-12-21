"""Native, local-only Mac BP inbox. No model or cloud operations."""
import argparse
from collections import defaultdict
from pathlib import Path
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
import webbrowser

from wangchuan.local_paths import default_data_dir
from wangchuan_replay.records import digest
from .field_review_gui import FieldReviewForm
from .weekly_gui import open_weekly
from .workspace import ResearchWorkspace


def _sha(frame):
    return frame.get('image_sha256') or frame.get('sha256') or ''


def _scope(entry):
    return entry.get('collector_id'), entry.get('role_id')


def _table(parent, columns, *, tree=False):
    box = ttk.Frame(parent)
    box.pack(fill='both', expand=True, pady=6)
    table = ttk.Treeview(box, columns=[k for k, _ in columns], selectmode='browse',
                         show='tree headings' if tree else 'headings', height=10)
    for name, width in columns:
        table.heading(name, text=name)
        table.column(name, width=width)
    scroll = ttk.Scrollbar(box, orient='vertical', command=table.yview)
    table.configure(yscrollcommand=scroll.set)
    scroll.pack(side='right', fill='y')
    table.pack(fill='both', expand=True)
    return table


class MacInbox:
    def __init__(self, root, workspace):
        self.root, self.ws = root, workspace
        root.title('忘川 · Mac 待审核')
        root.geometry('1130x680')
        root.minsize(930, 540)
        bar = ttk.Frame(root, padding=10)
        bar.pack(fill='x')
        ttk.Button(bar, text='刷新队列', command=self.refresh).pack(side='left')
        self.alias = ttk.Button(bar, text='本机别名', command=self.rename)
        self.alias.pack(side='left')
        self.import_button = ttk.Button(bar, text='导入报告', command=self.import_report)
        self.import_button.pack(side='left')
        ttk.Button(bar, text='自然周复盘', command=lambda: open_weekly(root, workspace=self.ws)).pack(side='left')
        ttk.Label(bar, text='只在本机核对，原图可能含姓名。').pack(side='right')
        left = ttk.Frame(root, padding=10)
        left.pack(side='left', fill='both', expand=True)
        right = ttk.Frame(root, padding=10)
        right.pack(side='left', fill='both', expand=True)
        self.tree = _table(left, [('帧数', 45), ('状态', 85)], tree=True)
        self.tree.heading('#0', text='设备 · 角色 / 片段')
        self.tree.column('#0', width=325)
        self.tree.bind('<<TreeviewSelect>>', self.select)
        self.note = tk.StringVar(root)
        ttk.Label(right, textvariable=self.note, wraplength=510).pack(anchor='w')
        self.frames = _table(right, [('序号', 50), ('采集时间', 230), ('画面摘要', 180)])
        self.choice = ttk.Combobox(right, state='readonly', width=55)
        self.choice.pack(fill='x')
        self.actions = ttk.Frame(right)
        self.actions.pack(fill='x', pady=8)
        self.bind_button = ttk.Button(self.actions, text='核对并绑定', state='disabled')
        self.bind_button.configure(command=self.bind)
        self.bind_button.pack(side='right')
        self.review_button = ttk.Button(self.actions, text='字段审核', command=self.review)
        self.review_button.pack(side='left')
        ttk.Button(self.actions, text='查看选中帧原图', command=self.open_frame).pack(side='left')
        self.choice.bind('<<ComboboxSelected>>', self.check_case)
        self.message = tk.StringVar(root)
        ttk.Label(right, textvariable=self.message, wraplength=480).pack(anchor='w')
        self.refresh()

    def refresh(self):
        selected = self.clip['session_id'] if getattr(self, 'clip', None) else None
        groups = defaultdict(list)
        for row in self.ws.list_bp_analysis_entries():
            groups[_scope(row)].append(row)
        self.tree.delete(*self.tree.get_children())
        self.clips = {}
        for (device, role), entries in groups.items():
            alias = self.ws._setting('mac-alias:' + digest([device, role]), '')
            label = f"设备 {(device or '未知')[:8]} · {alias or '角色'} {(role or '未认领')[:8]}"
            group = self.tree.insert('', 'end', text=label, open=True)
            for row in entries:
                status = '待审核' if row['status'] == 'needs_review' else '已关联'
                item = self.tree.insert(group, 'end', text=row['session_id'],
                                        values=(row['frame_count'], status))
                self.clips[item] = row
                if row['session_id'] == selected:
                    self.tree.selection_set(item)
                    self.tree.see(item)
        self.select()

    def select(self, event=None):
        selection = self.tree.selection()
        clip = self.clips.get(selection[0]) if selection else None
        # Treeview also queues a selection event when refresh restores the same row.
        if event is not None and clip is self.clip:
            return
        self.clip = clip
        self.alias.configure(state='disabled')
        self.bind_button.configure(state='disabled')
        self.frames.delete(*self.frames.get_children())
        self.review_button.configure(state='disabled')
        self.message.set('')
        self.choice.set('')
        self.choice.configure(values=[])
        self.ws.set_active_role(None)
        if not self.clip:
            self.note.set('请选择左侧片段。' if self.clips else '暂无片段。Mac 接收后请刷新队列。')
            return
        device, role = _scope(self.clip)
        self.ws.set_active_role(role, collector_id=device)
        received = 'Mac 已收' if self.clip.get('received') else '接收待核'
        self.note.set(f"设备 {device or '未知'}\n角色 {role or '未认领'}\n{received} · "
                      f"已关联 {len(self.clip.get('bindings', {}))} 局")
        for frame in self.clip.get('frames', []):
            self.frames.insert('', 'end', values=(frame.get('sequence', '?'),
                               frame.get('captured_at') or '时间待核', _sha(frame)[:20]))
        if device and role:
            self.alias.configure(state='normal')
            self.cases = self.ws.role_cases()
            self.choice.configure(values=[f"{i+1}. {row['match_id']} · 修订 {row['revision']}"
                                          for i, row in enumerate(self.cases)])
            self.message.set('请手动选择同设备、同角色的案例。' if self.cases else '请先导入同设备、同角色的报告。')
        else:
            self.message.set('设备或角色未知，仅可查看证据，暂不能绑定。')

    def rename(self):
        key = 'mac-alias:' + digest(list(_scope(self.clip)))
        label = simpledialog.askstring('本机别名', '仅本机显示，留空恢复默认名称。',
                                       parent=self.root, initialvalue=self.ws._setting(key, ''))
        if label is not None:
            self.ws._set(key, label.strip()[:40])
            self.refresh()

    def check_case(self, event=None):
        self.bind_button.configure(state='disabled')
        self.review_button.configure(state='disabled')
        if self.choice.current() < 0:
            return
        row = self.cases[self.choice.current()]
        raw = self.ws.cases.get(row['case_id'])['raw_record']
        if _scope(raw) != _scope(self.clip):
            self.message.set('来源已变化，请刷新队列。')
            return
        self.review_button.configure(state='normal')
        hashes = {_sha(f) for f in raw.get('source_frames', [])} - {''}
        self.shared = sorted(hashes.intersection(_sha(f) for f in self.clip.get('frames', [])))
        if self.shared:
            self.bind_button.configure(state='normal')
            self.message.set(f'共同画面 {len(self.shared)} 张 · {self.shared[0][:20]}…')
        else:
            self.message.set('未发现共同画面证据，不能绑定。')

    def bind(self):
        row = self.cases[self.choice.current()]
        device, role = _scope(self.clip)
        question = (f"设备 {device}\n角色 {role}\n片段 {self.clip['session_id']}\n"
                    f"案例 {row['match_id']} · 修订 {row['revision']}\n"
                    f"共同画面 SHA-256\n{self.shared[0]}\n\n已核对来源、角色与画面属于同一局，确认绑定？")
        if not messagebox.askyesno('核对片段与案例', question, parent=self.root, default='no'):
            return
        current = next((c for c in self.ws.list_bp_analysis_entries()
                        if c['session_id'] == self.clip['session_id']), None)
        if current != self.clip:
            self.refresh()
            self.message.set('片段已变化，请重新核对。')
            return
        try:
            saved = self.ws.bind_bp_clip(self.clip['session_id'], row['case_id'],
                                         expected_revision=row['revision'], include_history=False)
        except (ValueError, KeyError, sqlite3.Error) as exc:
            self.message.set(f'未绑定，请刷新并核对。{exc}')
            return
        self.refresh()
        missing = ['审核字段' if name == 'reviewed_fields' else name for name in saved['missing']]
        self.message.set('已绑定。' + ('待核对 ' + '、'.join(missing) if missing else '审核完成。'))

    def open_frame(self):
        selection = self.frames.selection()
        if not selection:
            self.message.set('请先选择一帧。')
            return
        from .vision_media import resolve_image
        frame = self.clip['frames'][self.frames.index(selection[0])]
        try:
            path, _ = resolve_image(self.ws.directory.parent / 'bp-sync', self.clip['session_id'],
                                    dict(frame, sha256=_sha(frame)))
            webbrowser.open(path.as_uri())
        except (OSError, ValueError):
            self.message.set('本机 BP 缓存中没有可验证的原图。')

    def import_report(self):
        path = filedialog.askopenfilename(parent=self.root, filetypes=[('本地报告', '*.json')])
        if path:
            try:
                counts = self.ws.import_cases(path)
                self.refresh()
                self.message.set(f"已读取 {counts['total']} 局，新增 {counts['created']} 局。")
            except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error, RecursionError):
                self.message.set('导入失败，请检查文件格式、来源和报告指纹。')

    def review(self):
        case_id = self.cases[self.choice.current()]['case_id']
        detail = self.ws.case_detail(case_id)
        win = tk.Toplevel(self.root)
        win.title('字段审核 · ' + detail['case']['match_id'])
        win.geometry('840x650')
        canvas = tk.Canvas(win, highlightthickness=0)
        scroll = ttk.Scrollbar(win, orient='vertical', command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        canvas.pack(fill='both', expand=True)
        host = ttk.Frame(canvas, padding=10)
        canvas.create_window((0, 0), window=host, anchor='nw')
        host.bind('<Configure>', lambda _: canvas.configure(scrollregion=canvas.bbox('all')))
        reviewer = tk.StringVar(win)

        def media():
            path = filedialog.askdirectory(parent=win, title='选择素材根目录')
            if path:
                self.ws.set_media_root(case_id, path)

        def image():
            try:
                webbrowser.open(self.ws.source_image_path(case_id).as_uri())
            except (OSError, ValueError):
                form.state.set('请检查素材目录和对决原图。')

        def save():
            try:
                changes = form.values()
                if not reviewer.get().strip() or not changes:
                    form.state.set('请填写审核人并修改字段。')
                    return
                self.ws.review_case(case_id, expected_revision=form.revision, changes=changes,
                                    reviewer=reviewer.get().strip())
            except (ValueError, KeyError, sqlite3.Error) as exc:
                form.state.set(f'保存失败，请核对。{exc}')
                return
            win.destroy()
            self.refresh()

        form = FieldReviewForm(host, reviewer, save, lambda: form.fill_proposal(), media, image)
        form.load(detail)
        form.set_busy(False)
        win.grab_set()


def main(argv=None):
    parser = argparse.ArgumentParser(description='忘川 Mac 本地 BP 待审核队列')
    parser.add_argument('--workspace', type=Path, default=default_data_dir() / 'research')
    args = parser.parse_args(argv)
    root = tk.Tk()
    workspace = ResearchWorkspace(args.workspace.expanduser())
    try:
        MacInbox(root, workspace)
        root.mainloop()
    finally:
        workspace.close()


if __name__ == '__main__':
    main()
