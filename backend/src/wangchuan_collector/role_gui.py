"""Local game role selection, separate from device and account registration."""
from tkinter import messagebox, simpledialog, ttk


def role_label(role):
    if not role:
        return '归属未知'
    return ' · '.join(filter(None, (role['name'], role['server'], role['role_id'][:8])))


class RoleDialog(simpledialog.Dialog):
    def body(self, parent):
        ttk.Label(parent, text='游戏昵称（必填）').grid(sticky='w')
        self.name = ttk.Entry(parent, width=34)
        self.name.grid(sticky='ew', pady=(4, 12))
        ttk.Label(parent, text='区服（可选，可区分同名角色）').grid(sticky='w')
        self.server = ttk.Entry(parent, width=34)
        self.server.grid(sticky='ew', pady=(4, 12))
        ttk.Label(parent, text='仅保存在本机。请勿填写登录账号或密码。').grid(sticky='w')
        return self.name

    def buttonbox(self):
        row = ttk.Frame(self)
        row.pack(fill='x', padx=6, pady=8)
        ttk.Button(row, text='取消', command=self.cancel).pack(side='right')
        ttk.Button(row, text='新增并选择', command=self.ok, style='Primary.TButton').pack(side='right', padx=6)
        self.bind('<Return>', self.ok)
        self.bind('<Escape>', self.cancel)

    def validate(self):
        if not self.name.get().strip():
            messagebox.showinfo('新增角色', '请输入游戏昵称。', parent=self)
            return False
        return True

    def apply(self):
        self.result = self.name.get().strip(), self.server.get().strip()


class RolePanel:
    def __init__(self, view, store, recorder, on_change):
        self.view, self.store, self.recorder = view, store, recorder
        self.on_change = on_change
        self.roles = store.list_roles()
        view.role_box.bind('<<ComboboxSelected>>', self.select)
        view.buttons['role-add'].configure(command=self.add)
        self.refresh()

    def label(self, role_id):
        return role_label(next((r for r in self.roles if r['role_id'] == role_id), None))

    def refresh(self):
        box = self.view.role_box
        self.roles = self.store.list_roles()
        box['values'] = [role_label(role) for role in self.roles]
        current = self.store.current_role()
        if current:
            box.set(role_label(current))
            self.view.role_status.set('当前角色  ' + role_label(current))
        else:
            last = self.store.last_role()
            box.set('上次：' + role_label(last) + '（请重新选择）' if last else '请新增或选择游戏角色')
            self.view.role_status.set('当前角色  未选择')
        self.lock(self.recorder.active)

    def lock(self, active):
        self.view.role_box.configure(state='disabled' if active else 'readonly')
        self.view.buttons['role-add'].configure(state='disabled' if active else 'normal')

    def add(self):
        if self.recorder.active:
            return
        values = RoleDialog(self.view.root, '新增角色').result
        if not values or self.recorder.active:
            return
        try:
            role = self.store.register_role(*values)
        except (ValueError, RuntimeError, OSError) as error:
            self.view.notice.set(str(error))
            return
        self.choose(role, new=True)

    def select(self, event):
        index = self.view.role_box.current()
        if self.recorder.active or not 0 <= index < len(self.roles):
            self.refresh()
            return
        self.choose(self.roles[index])

    def choose(self, role, *, new=False):
        try:
            self.store.select_role(role['role_id'])
        except (ValueError, RuntimeError, OSError) as error:
            self.view.notice.set(str(error))
            self.refresh()
            return
        self.refresh()
        self.view.notice.set(f'已选择 {role_label(role)}。请核对游戏内角色后开始采集。')
        self.on_change(new)

    def confirm(self, device):
        role = self.store.current_role()
        if not role:
            self.view.notice.set('请先新增或选择当前游戏角色。')
            self.view.role_box.focus_set()
            return False
        return messagebox.askyesno(
            '核对当前游戏角色', f'{device}\n\n当前游戏角色：{role_label(role)}\n'
            '请核对游戏内昵称。采集期间角色锁定，换号前请先停止采集。\n\n确认开始采集？',
            default=messagebox.NO, parent=self.view.root)


def claim_record(view, store, record, source, owner):
    """Only an explicit local correction may attach a role to legacy evidence."""
    undo = record.get('role_claimed')
    current = store.current_role()
    if record.get('role_id') and not undo:
        view.notice.set('采集时已记录角色，不能重新认领。')
        return
    if not undo and not current:
        view.notice.set('请先在采集页选择要认领旧局的角色。')
        return
    sid = record.get('session_id') or record['id']
    action = '撤回认领' if undo else '认领旧局'
    role = owner if undo else role_label(current)
    if not messagebox.askyesno(action,
            f"{source} · {sid[:8]} · {record['frames']} 帧\n来源设备：{store.collector_id[:8]}\n"
            f"时间：{record['started_at']}\n角色：{role}\n\n"
            f"只修改本机归属，保留修订记录，不会上传。确认{action}？",
            default=messagebox.NO, parent=view.root):
        return
    try:
        store.claim_records([sid], None if undo else current['role_id'])
    except (ValueError, RuntimeError, OSError) as error:
        view.notice.set(f'{action}未完成：{error}')
    else:
        view.notice.set(f'{source} {sid[:8]} 已撤回认领。' if undo else
                        f'{source} {sid[:8]} 已由 {role} 认领。')
        return True
