"""Tk-only field form: values remain proposals until explicit human confirmation."""
import tkinter as tk
from tkinter import ttk


class FieldReviewForm:
    def __init__(self, host, reviewer, save, proposal, media, open_image):
        self.case_id = self.revision = None
        self.proposal = None
        self.baseline = {}
        self.state = tk.StringVar(host, value='先在案例分析中选择一局。')
        ttk.Label(host,textvariable=self.state,wraplength=650).pack(anchor='w',pady=10)
        row=ttk.Frame(host);row.pack(fill='x',pady=8)
        self.buttons=[]
        for title,action in (('选择素材目录',media),('打开对决原图',open_image),
                             ('填入最新读图提案',proposal),('确认并保存字段',save)):
            button=ttk.Button(row,text=title,command=action);button.pack(side='left',padx=(0,8));self.buttons.append(button)
        self.side=tk.StringVar(host,value='unknown')
        self.mode=tk.StringVar(host,value='unknown')
        self.draft_mode=tk.StringVar(host,value='unknown')
        self.result=tk.StringVar(host,value='unknown')
        self.widgets=[]
        for label,variable,values in (('我方屏幕侧',self.side,('unknown','left','right')),
            ('玩法',self.mode,('unknown','target')),
            ('已核对 BP 规则',self.draft_mode,('unknown','five_of_five','five_of_six')),('胜负（我方）',self.result,('unknown','win','loss'))):
            row=ttk.Frame(host);row.pack(fill='x',pady=5)
            ttk.Label(row,text=label,width=16).pack(side='left')
            box=ttk.Combobox(row,textvariable=variable,values=values,state='readonly',width=24)
            box.pack(side='left');self.widgets.append(box)
        ttk.Label(host,text='target=金戈，规则须单独核对。five_of_five=五选五，five_of_six=六选五，unknown=未知。名单是物理卡位，不能当逐手顺序。',wraplength=650).pack(anchor='w',pady=10)
        self.accept_names = tk.BooleanVar(host)
        self.proposed_fields = {}
        self.confirm_names = ttk.Checkbutton(host, text='我已逐名核对，保存时一并确认所列未改名的提案',
                                             variable=self.accept_names)
        self.confirm_names.pack(anchor='w')
        self.widgets.append(self.confirm_names)
        self.names={}
        for side,label in (('left','屏幕左侧'),('right','屏幕右侧')):
            group=ttk.LabelFrame(host,text=label);group.pack(fill='x',pady=8)
            variables=[]
            for index in range(5):
                row=ttk.Frame(group);row.pack(fill='x',padx=10,pady=3)
                ttk.Label(row,text=f'卡位 {index}',width=12).pack(side='left')
                value=tk.StringVar(host);entry=ttk.Entry(row,textvariable=value,width=34)
                entry.pack(side='left',fill='x',expand=True);self.widgets.append(entry);variables.append(value)
            self.names[side]=variables
        self.bans = {}
        self.picks = {}
        for side, label in (('left', '屏幕左侧'), ('right', '屏幕右侧')):
            row = ttk.Frame(host); row.pack(fill='x', pady=3)
            ttk.Label(row, text=f'{label} Ban（逗号分隔）', width=20).pack(side='left')
            value = tk.StringVar(host)
            entry = ttk.Entry(row, textvariable=value, width=48)
            entry.pack(side='left', fill='x', expand=True)
            self.widgets.append(entry); self.bans[side] = value
            row = ttk.Frame(host); row.pack(fill='x', pady=3)
            ttk.Label(row, text=f'{label} 逐手（逗号分隔）', width=20).pack(side='left')
            value = tk.StringVar(host)
            entry = ttk.Entry(row, textvariable=value, width=48)
            entry.pack(side='left', fill='x', expand=True)
            self.widgets.append(entry); self.picks[side] = value
        row=ttk.Frame(host);row.pack(fill='x',pady=10)
        ttk.Label(row,text='审核人',width=16).pack(side='left')
        entry=ttk.Entry(row,textvariable=reviewer);entry.pack(side='left');self.widgets.append(entry)
        ttk.Label(host,text='Ban 和逐手均按当前手工填写保存。Ban 留空表示未知，明确无 Ban 请填“无”，逐手按实际顺序填写。无图时属于人工声明，规范名士ID缺失仍待映射。',wraplength=650).pack(anchor='w')
        self.set_busy(False)

    def load(self, detail):
        case=detail['case'];self.proposal=detail.get('field_proposal')
        changed=(self.case_id,self.revision)!=(case['case_id'],case['revision'])
        self.case_id,self.revision=case['case_id'],case['revision']
        if changed:
            self.accept_names.set(False)
            self.proposed_fields.clear()
            raw=case.get('raw_record',{});fields=raw.get('fields',{})
            self.side.set(raw.get('our_screen_side') or 'unknown')
            for key,var in (('mode',self.mode),('result',self.result)):
                field=fields.get(key,{})
                value=field.get('value') if field.get('status')=='confirmed' else None
                if isinstance(value,dict):value=value.get('value')
                var.set(value or 'unknown')
            self.draft_mode.set(fields.get('draft_mode', {}).get('value') or raw.get('draft_mode') or 'unknown')
            for side,variables in self.names.items():
                field=fields.get('lineup_'+side,{})
                values=(field.get('value') or []) if field.get('status')=='confirmed' else []
                pending = [i for i, v in enumerate(values[:5]) if isinstance(v, dict)
                           and v.get('status') == 'proposed' and v.get('name')]
                if pending:
                    self.proposed_fields['lineup_' + side] = pending
                for index,var in enumerate(variables):
                    value=values[index] if index<len(values) and isinstance(values[index],dict) else {}
                    var.set(value.get('name') or '')
                for key, target in ((f'ban_{side}', self.bans[side]), (f'pick_{side}', self.picks[side])):
                    field = fields.get(key, {})
                    values = field.get('value') if field.get('status') == 'confirmed' else []
                    target.set('无' if key.startswith('ban_') and field.get('status') == 'confirmed'
                               and values == [] else ','.join(v.get('name', '') for v in values or [] if isinstance(v, dict)))
            self.baseline = self._values()
        conflicts = case.get('metadata', {}).get('source_conflicts', [])
        status='有待核对读图提案' if self.proposal and not self.proposal.get('stale') else '暂无当前有效读图提案'
        conflict_note = ' 上游与本地审核冲突：' + '、'.join(conflicts) if conflicts else ''
        self.state.set(f"{case['match_id']} · 本地修订 {case['revision']} · {status}。保存后旧分析失效。{conflict_note}")

    def fill_proposal(self):
        if not self.proposal or self.proposal.get('stale'):
            return False
        for slot in self.proposal['slots']:
            self.names[slot['screen_side']][slot['slot_index']].set(slot['name'] or '')
        self.state.set('已填入模型候选，尚未确认。核对原图后再保存；只改名单，不推断我方或胜负。')
        return True

    def values(self):
        values = self._values()
        for key, positions in self.proposed_fields.items():
            if (not self.accept_names.get() and values[key] != self.baseline[key]
                    and any(values[key][i] == self.baseline[key][i] for i in positions)):
                raise ValueError('本侧尚有未改名的提案。请核对后勾选确认，或清空未核实的姓名。')
        return {key: value for key, value in values.items()
                if key not in self.baseline or self.baseline[key] != value
                or (self.accept_names.get() and key in self.proposed_fields)}

    def _values(self):
        out={key:[v.get().strip() or None for v in variables] for key,variables in self.names.items()}
        out={'lineup_'+k:v for k,v in out.items()}
        for side in ('left', 'right'):
            text = self.bans[side].get().strip()
            out['ban_' + side] = None if not text else [] if text == '无' else [
                {'name': n.strip(), 'blocked_for': 'right' if side == 'left' else 'left'}
                for n in text.replace('，', ',').split(',') if n.strip()]
            out['pick_' + side] = [{'name': n.strip(), 'pick_no': index}
                                   for index, n in enumerate(self.picks[side].get().split(','), 1)
                                   if n.strip()]
        out.update(draft_mode=self.draft_mode.get(), our_screen_side=None if self.side.get()=='unknown' else self.side.get(),
                   mode=None if self.mode.get()=='unknown' else self.mode.get(),
                   result=None if self.result.get()=='unknown' else self.result.get())
        return out

    def set_busy(self,busy):
        for button in self.buttons:button.configure(state='disabled' if busy or not self.case_id else 'normal')
        for widget in self.widgets:
            widget.configure(state='disabled' if busy else ('readonly' if isinstance(widget,ttk.Combobox) else 'normal'))
