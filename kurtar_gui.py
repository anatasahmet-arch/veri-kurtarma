"""Veri kurtarma arayuzu (tkinter). Calistirma: python kurtar_gui.py"""

import ctypes
import os
import queue
import string
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import kurtar_core as core


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def list_drives():
    return [f"{L}:" for L in string.ascii_uppercase
            if os.path.exists(f"{L}:\\")]


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Veri Kurtarma (imza taramali)")
        self.geometry("780x680")
        self.minsize(700, 620)
        self.q = queue.Queue()
        self.cancel_event = None
        self.last_out = None
        self._build()
        self.after(100, self._poll)

    # ------------------------------------------------------------ arayuz
    def _build(self):
        pad = {"padx": 8, "pady": 4}

        # Kaynak
        src = ttk.LabelFrame(self, text="1. Kaynak")
        src.pack(fill="x", padx=10, pady=(10, 4))

        self.mode = tk.StringVar(value="drive")
        row = ttk.Frame(src)
        row.pack(fill="x", **pad)
        for text, val in (("Surucu", "drive"), ("Disk imaji / dosya", "file"),
                          ("Klasor", "folder")):
            ttk.Radiobutton(row, text=text, value=val, variable=self.mode,
                            command=self._mode_changed).pack(side="left", padx=6)

        row2 = ttk.Frame(src)
        row2.pack(fill="x", **pad)
        ttk.Label(row2, text="Kaynak:").pack(side="left")
        self.drive_var = tk.StringVar(value=(list_drives() or ["C:"])[0])
        self.drive_box = ttk.Combobox(row2, textvariable=self.drive_var,
                                      values=list_drives(), width=8,
                                      state="readonly")
        self.drive_box.pack(side="left", padx=6)
        self.path_var = tk.StringVar()
        self.path_entry = ttk.Entry(row2, textvariable=self.path_var)
        self.path_btn = ttk.Button(row2, text="Gozat...", command=self._browse_src)
        self.path_entry.pack(side="left", fill="x", expand=True, padx=6)
        self.path_btn.pack(side="left")
        self._mode_changed()

        # Dosya turleri
        typ = ttk.LabelFrame(self, text="2. Kurtarilacak dosya turleri")
        typ.pack(fill="x", padx=10, pady=4)
        self.img_var = tk.BooleanVar(value=True)
        self.off_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(typ, text="Resimler (JPG, PNG, GIF, BMP)",
                        variable=self.img_var).pack(anchor="w", **pad)
        ttk.Checkbutton(typ, text="Office (DOCX, XLSX, PPTX, DOC, XLS, PPT)",
                        variable=self.off_var).pack(anchor="w", **pad)

        # Tarama yontemi
        met = ttk.LabelFrame(self, text="Tarama yontemi")
        met.pack(fill="x", padx=10, pady=4)
        self.ntfs_var = tk.BooleanVar(value=True)
        self.carve_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(met, text="NTFS: silinmis dosya adlari ve klasorleri geri yukle "
                                  "(surucu/imaj, yonetici gerekir)",
                        variable=self.ntfs_var).pack(anchor="w", **pad)
        ttk.Checkbutton(met, text="Ham imza taramasi (carving): NTFS'te bulunamayanlari da ara",
                        variable=self.carve_var).pack(anchor="w", **pad)

        # Secenekler
        opt = ttk.LabelFrame(self, text="3. Kurtarma secenekleri")
        opt.pack(fill="x", padx=10, pady=4)

        r = ttk.Frame(opt)
        r.pack(fill="x", **pad)
        ttk.Label(r, text="Hedef klasor:").pack(side="left")
        self.out_var = tk.StringVar(
            value=os.path.join(os.path.expanduser("~"), "Desktop", "Kurtarilan"))
        ttk.Entry(r, textvariable=self.out_var).pack(side="left", fill="x",
                                                     expand=True, padx=6)
        ttk.Button(r, text="Gozat...", command=self._browse_out).pack(side="left")

        r2 = ttk.Frame(opt)
        r2.pack(fill="x", **pad)
        ttk.Label(r2, text="Min. boyut (KB):").pack(side="left")
        self.min_var = tk.IntVar(value=1)
        ttk.Spinbox(r2, from_=0, to=100000, width=8,
                    textvariable=self.min_var).pack(side="left", padx=6)
        ttk.Label(r2, text="Max. boyut (MB):").pack(side="left", padx=(14, 0))
        self.max_var = tk.IntVar(value=100)
        ttk.Spinbox(r2, from_=1, to=4096, width=8,
                    textvariable=self.max_var).pack(side="left", padx=6)

        r3 = ttk.Frame(opt)
        r3.pack(fill="x", **pad)
        self.dup_var = tk.BooleanVar(value=True)
        self.group_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(r3, text="Ayni icerikli dosyalari atla (SHA-256)",
                        variable=self.dup_var).pack(side="left")
        ttk.Checkbutton(r3, text="Tur klasorlerine ayir (Resim/Office)",
                        variable=self.group_var).pack(side="left", padx=14)

        # Eylem
        act = ttk.Frame(self)
        act.pack(fill="x", padx=10, pady=6)
        self.start_btn = ttk.Button(act, text="Tara ve Kurtar", command=self.start)
        self.start_btn.pack(side="left")
        self.cancel_btn = ttk.Button(act, text="Iptal", command=self.cancel,
                                     state="disabled")
        self.cancel_btn.pack(side="left", padx=6)
        self.open_btn = ttk.Button(act, text="Hedef klasoru ac",
                                   command=self._open_out, state="disabled")
        self.open_btn.pack(side="left", padx=6)

        self.status = tk.StringVar(value="Hazir.")
        ttk.Label(self, textvariable=self.status).pack(fill="x", padx=12)
        self.pbar = ttk.Progressbar(self, maximum=100)
        self.pbar.pack(fill="x", padx=12, pady=4)

        self.log = tk.Text(self, height=14, wrap="word", state="disabled")
        self.log.pack(fill="both", expand=True, padx=10, pady=(0, 4))

        warn = "" if is_admin() else \
            "Uyari: Yonetici olarak calistirilmadi. Surucu taramasi icin gerekli."
        ttk.Label(self, text=warn, foreground="#b00").pack(fill="x", padx=12,
                                                            pady=(0, 8))

    # -------------------------------------------------------- yardimcilar
    def _mode_changed(self):
        drive = self.mode.get() == "drive"
        if drive:
            self.path_entry.pack_forget()
            self.path_btn.pack_forget()
            self.drive_box.pack(side="left", padx=6)
        else:
            self.drive_box.pack_forget()
            self.path_entry.pack(side="left", fill="x", expand=True, padx=6)
            self.path_btn.pack(side="left")

    def _browse_src(self):
        if self.mode.get() == "file":
            p = filedialog.askopenfilename(title="Disk imaji / dosya secin")
        else:
            p = filedialog.askdirectory(title="Klasor secin")
        if p:
            self.path_var.set(p)

    def _browse_out(self):
        p = filedialog.askdirectory(title="Kurtarilan dosyalar icin klasor")
        if p:
            self.out_var.set(p)

    def _source(self):
        if self.mode.get() == "drive":
            return self.drive_var.get().strip()
        return self.path_var.get().strip()

    def _log_line(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_running(self, running):
        self.start_btn.configure(state="disabled" if running else "normal")
        self.cancel_btn.configure(state="normal" if running else "disabled")

    # ---------------------------------------------------------- islemler
    def start(self):
        source = self._source()
        out = self.out_var.get().strip()
        if not source:
            messagebox.showwarning("Eksik bilgi", "Kaynak secilmedi.")
            return
        if not out:
            messagebox.showwarning("Eksik bilgi", "Hedef klasor secilmedi.")
            return

        exts = set()
        if self.img_var.get():
            exts |= set(core.IMAGE_EXTS)
        if self.off_var.get():
            exts |= set(core.OFFICE_EXTS)
        if not exts:
            messagebox.showwarning("Eksik bilgi", "En az bir dosya turu secin.")
            return

        if self.mode.get() == "drive":
            if not is_admin():
                messagebox.showwarning(
                    "Yonetici gerekli",
                    "Surucu taramasi icin uygulamayi yonetici olarak calistirin.")
                return
            if os.path.splitdrive(os.path.abspath(out))[0].upper() == \
                    source.upper().rstrip("\\"):
                messagebox.showerror(
                    "Hata", "Hedef klasor taranan surucu uzerinde olamaz.")
                return

        opts = core.Options(
            out_dir=out,
            exts=exts,
            min_size_kb=max(0, int(self.min_var.get())),
            max_size_mb=max(1, int(self.max_var.get())),
            skip_duplicates=self.dup_var.get(),
            group_by_type=self.group_var.get(),
            ntfs=self.ntfs_var.get(),
            carve=self.carve_var.get(),
        )
        if not opts.ntfs and not opts.carve:
            messagebox.showwarning("Eksik bilgi", "En az bir tarama yontemi secin.")
            return
        ok = messagebox.askyesno(
            "Onay",
            f"Kaynak: {source}\nHedef: {out}\n"
            f"Turler: {', '.join(sorted(exts))}\n\n"
            "Kaynak sadece okunur. Devam edilsin mi?")
        if not ok:
            return

        self.last_out = out
        self.open_btn.configure(state="disabled")
        self.cancel_event = threading.Event()
        self._set_running(True)
        self.pbar["value"] = 0
        self._log_line(f"--- Basladi: {source} ---")
        threading.Thread(target=self._worker, args=(source, opts),
                         daemon=True).start()

    def _worker(self, source, opts):
        def progress(msg, frac):
            self.q.put(("progress", msg, frac))
        try:
            rep = core.run_recovery(source, opts, progress, self.cancel_event)
            self.q.put(("done", rep, None))
        except Exception as e:
            self.q.put(("error", str(e), None))

    def cancel(self):
        if self.cancel_event:
            self.cancel_event.set()
            self.status.set("Iptal ediliyor...")

    def _open_out(self):
        if self.last_out and os.path.isdir(self.last_out):
            os.startfile(self.last_out)

    def _show_report(self, rep):
        lines = [f"Toplam kurtarilan: {rep.total} dosya "
                 f"({rep.total_bytes / (1024 * 1024):.1f} MB)"]
        for ext, n in sorted(rep.counts.items()):
            lines.append(f"  {ext}: {n}")
        if rep.duplicates:
            lines.append(f"Ayni icerikli atlanan: {rep.duplicates}")
        lines.extend(f"Not: {n}" for n in rep.notes)
        if rep.errors:
            lines.append(f"Okuma hatasi: {len(rep.errors)} (ilk 5):")
            lines.extend("  " + e for e in rep.errors[:5])
        lines.append(f"Hedef: {self.last_out}")
        text = "\n".join(lines)
        self._log_line(text)
        self.status.set(f"Bitti: {rep.total} dosya kurtarildi.")
        self.open_btn.configure(state="normal")
        messagebox.showinfo("Tamamlandi", text)

    # --------------------------------------------------------- dongu
    def _poll(self):
        try:
            while True:
                kind, a, b = self.q.get_nowait()
                if kind == "progress":
                    if b is not None:
                        self.pbar["value"] = b * 100
                        self.status.set(f"{a} %{b * 100:.0f}")
                    else:
                        self._log_line(a)
                        self.status.set(a[:150])
                elif kind == "done":
                    self._set_running(False)
                    self.pbar["value"] = 100
                    self._show_report(a)
                elif kind == "error":
                    self._set_running(False)
                    self._log_line(f"HATA: {a}")
                    messagebox.showerror("Hata", a)
        except queue.Empty:
            pass
        self.after(100, self._poll)


if __name__ == "__main__":
    App().mainloop()
