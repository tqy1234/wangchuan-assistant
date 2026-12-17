"""Player-labelled samples on the local PC. Only cropped features leave this form."""
from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from tkinter import filedialog, ttk

from PIL import Image, ImageTk

from wangchuan_research.coach import character_ids
from .gui_layout import ScrollPage
from .live_vision import _crop, _layout, calibrate


class Calibration(tk.Toplevel):
    def __init__(self, parent, path, source):
        super().__init__(parent)
        self.path = path
        self.title("校准金戈选人画面")
        self.geometry(f"780x{min(740, self.winfo_screenheight() - 100)}")
        page = ScrollPage(self)
        page.pack(fill="both", expand=True)
        self.bind("<MouseWheel>", page.wheel)
        body = page.body
        self.status = tk.StringVar(self)
        self.seconds = tk.StringVar(self)
        self.scope = tk.StringVar(self)
        self.confirmed = tk.BooleanVar(self)
        self.names, self.photos = [], []
        self.image = None
        ttk.Label(body, text="只选我方在左、右下角为橙色「确定」的金戈选人原图。"
                  "依次添加不同秒数、禁用和卡面。仅在本机保存局部特征和标注。", wraplength=660).pack(anchor="w")
        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=8)
        self.choose_button = ttk.Button(bar, text="换一张", command=self.choose)
        self.choose_button.pack(side="left")
        ttk.Label(bar, text="   剩余秒数 ").pack(side="left")
        ttk.Combobox(bar, width=4, values=list(range(1, 11)), state="readonly",
                     textvariable=self.seconds).pack(side="left")
        ttk.Label(bar, text="   左侧禁用图标作用于 ").pack(side="left")
        ttk.Combobox(bar, width=6, values=("我方", "对方"), state="readonly",
                     textvariable=self.scope).pack(side="left")
        ttk.Label(bar, text="  右侧相反").pack(side="left")
        self.form = ttk.Frame(body)
        self.form.pack(fill="x")
        ttk.Checkbutton(body, text="已核对手次和禁用范围。双方从中线向外锁定，已排除当前卡和预选。",
                        variable=self.confirmed).pack(anchor="w", pady=8)
        self.save = ttk.Button(body, text="保存本帧校准", command=self.write)
        self.save.pack(anchor="w")
        ttk.Label(body, textvariable=self.status, wraplength=660).pack(anchor="w", pady=6)
        self.choose(source)

    def _background(self, task, complete):
        self.choose_button.configure(state="disabled")
        self.save.configure(state="disabled")
        worker = ThreadPoolExecutor(max_workers=1)
        future = worker.submit(task)
        worker.shutdown(wait=False)

        def poll():
            if not future.done():
                self.after(25, poll)
                return
            self.choose_button.configure(state="normal")
            try:
                result = future.result()
            except Exception as exc:
                self.status.set(str(exc) if isinstance(exc, ValueError) else "无法读写校准，请检查原图和本机配置")
                if self.names:
                    self.save.configure(state="normal")
                return
            complete(result)

        self.after(25, poll)

    def choose(self, source=None):
        source = source or filedialog.askopenfilename(parent=self, title="选择本机 16:9 游戏原图",
                                                     filetypes=[("游戏画面", "*.png *.jpg *.jpeg")])
        if not source:
            return
        self.save.configure(state="disabled")
        for widget in self.form.winfo_children():
            widget.destroy()
        self.photos.clear()
        self.names.clear()
        self.confirmed.set(False)
        self.seconds.set("")
        self.status.set("读取本机原图…")

        def read():
            with Image.open(source) as image:
                hand, _ = _layout(image)
                return hand, image.convert("RGB")

        self._background(read, self._render)

    def _render(self, result):
        hand, self.image = result
        preview = self.image.resize((640, 360), Image.Resampling.BILINEAR).crop((0, 0, 640, 237))
        self.photos.append(ImageTk.PhotoImage(preview, master=self))
        ttk.Label(self.form, image=self.photos[-1]).grid(row=0, column=0, columnspan=6, sticky="w")
        for x, column in [(239, 0), (1043, 3)]:
            label = "左禁用" if not column else "右禁用"
            patch = _crop(self.image, (x - 28, 23, x + 28, 79))
            self.photos.append(ImageTk.PhotoImage(patch.resize((54, 54)), master=self))
            ttk.Label(self.form, image=self.photos[-1]).grid(row=1, column=column)
            self.field(label, 1, column + 1)
        for i in range(1, hand):
            self.field(f"我方第 {i} 手", i + 1, 1)
            self.field(f"对方第 {i} 手", i + 1, 4)
        self.status.set(f"第 {hand} 手，双方各已锁定 {hand-1} 人。请核对顶部秒数和名士姓名。")
        self.save.configure(state="normal")

    def field(self, label, row, column):
        value = tk.StringVar(self)
        self.names.append(value)
        ttk.Label(self.form, text=label).grid(row=row, column=column, padx=6)
        ttk.Entry(self.form, textvariable=value, width=14).grid(row=row, column=column + 1, padx=8, pady=2)

    def write(self):
        if not self.confirmed.get() or not self.seconds.get() or not self.scope.get() or not self.names:
            self.status.set("请确认手次、剩余秒数和两侧禁用范围")
            return
        values = [name.get().strip() for name in self.names]
        path, image, seconds = self.path, self.image, int(self.seconds.get())
        scope = "our" if self.scope.get() == "我方" else "opponent"
        self.status.set("保存本帧校准…")

        def write():
            if not all(name in character_ids() for name in values):
                raise ValueError("每个位置都需要填写名士库内可唯一识别的完整姓名")
            calibrate(path, image, remaining=seconds, our=values[2::2], opponent=values[3::2],
                      left_ban=values[0], right_ban=values[1], left_applies_to=scope)

        self._background(write, lambda _: self.status.set("已保存本帧。可换一张补充样本，重新启动实时读取后生效。"))
