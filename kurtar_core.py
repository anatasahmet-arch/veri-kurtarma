"""Veri kurtarma motoru (imza tabanli "file carving").

Bir surucu (ornegin C:), bir disk imaji dosyasi veya bir klasor icindeki ham
veriyi tarar; bilinen dosya basliklarini (JPG, PNG, GIF, BMP, DOCX, XLSX, PPTX,
DOC, XLS, PPT) bulur ve dosyanin gecerli bitis isaretine kadar olan kismini
hedef klasore yazar.

Notlar:
- Kaynaga yazmaz, sadece okur.
- Hedef klasor, surucu taramasinda ayni surucu uzerinde olamaz.
- Sadece ardisik (parcalanmamis) dosyalar geri alinabilir. Dosya adlari ve
  klasor yapisi genelde kaybolur; dosyalar ofset adiyla kaydedilir.
"""

import hashlib
import os
import re
import struct
import threading
from dataclasses import dataclass, field

CHUNK = 4 * 1024 * 1024      # tek seferde okunan blok
OVERLAP = 16                 # blok sinirinda kacan basliklar icin ortusme
SECTOR = 512

IMAGE_EXTS = ("jpg", "png", "gif", "bmp")
OFFICE_EXTS = ("docx", "xlsx", "pptx", "doc", "xls", "ppt")
CAT_IMAGE = "Resim"
CAT_OFFICE = "Office"

OLE_SIG = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# (baslik, tur, bu turu gerektiren uzantilar)
SIGNATURES = [
    (b"\xff\xd8\xff", "jpg", {"jpg"}),
    (b"\x89PNG\r\n\x1a\n", "png", {"png"}),
    (b"GIF87a", "gif", {"gif"}),
    (b"GIF89a", "gif", {"gif"}),
    (b"BM", "bmp", {"bmp"}),
    (b"PK\x03\x04", "zip", {"docx", "xlsx", "pptx"}),
    (OLE_SIG, "ole", {"doc", "xls", "ppt"}),
]


@dataclass
class Options:
    out_dir: str
    exts: set = field(default_factory=lambda: set(IMAGE_EXTS) | set(OFFICE_EXTS))
    min_size_kb: int = 1
    max_size_mb: int = 100
    skip_duplicates: bool = True
    group_by_type: bool = True
    ntfs: bool = False      # NTFS MFT taramasi (silinmis dosya adlari/klasorleri)
    carve: bool = True      # ham imza taramasi (carving)


@dataclass
class Report:
    counts: dict = field(default_factory=dict)
    total_bytes: int = 0
    duplicates: int = 0
    errors: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    @property
    def total(self):
        return sum(self.counts.values())


# ---------------------------------------------------------------- yardimcilar

def read_at(f, off, n):
    """Ofsetten n bayt oku. Ham surucu icin hizalama (512 bayt) gerekir."""
    aligned = off - (off % SECTOR)
    skip = off - aligned
    f.seek(aligned)
    # Ham surucude okuma boyu da sektor katı olmali (yoksa Errno 22)
    want = _align_up(n + skip)
    buf = bytearray()
    while len(buf) < want:
        part = f.read(want - len(buf))
        if not part:
            break
        buf += part
    return bytes(buf[skip:skip + n])


_DRIVE_RE = re.compile(r"^[A-Za-z]:\\?$")


def _is_folder(source):
    """'C:' gibi surucu harfleri, cwd'ye bagli oldugu icin klasor sayilmaz."""
    s = source.strip().strip('"')
    return not _DRIVE_RE.match(s) and os.path.isdir(s)


def _align_up(x):
    return ((x + SECTOR - 1) // SECTOR) * SECTOR


def _is_within(path, base):
    p = os.path.normcase(os.path.abspath(path))
    b = os.path.normcase(os.path.abspath(base))
    return p == b or p.startswith(b.rstrip(os.sep) + os.sep)


def _resolve_targets(source, out_dir):
    s = source.strip().strip('"')
    if not s:
        raise ValueError("Kaynak secilmedi.")
    if _DRIVE_RE.match(s):
        drive = s[0].upper()
        if os.path.splitdrive(out_dir)[0].upper() == drive + ":":
            raise ValueError(
                f"Hedef klasor kaynak surucu ({drive}:) uzerinde olamaz. "
                "Baska bir surucu secin.")
        return [rf"\\.\{drive}:"]
    if os.path.isfile(s):
        return [os.path.abspath(s)]
    if os.path.isdir(s):
        src = os.path.abspath(s)
        files = []
        for root, dirs, names in os.walk(src):
            # Cikti klasorunun kendisini taramayi atla (sonsuz dongu onlemi)
            dirs[:] = [d for d in dirs
                       if not _is_within(os.path.join(root, d), out_dir)]
            files.extend(os.path.join(root, n) for n in names)
        return files
    raise FileNotFoundError(f"Kaynak bulunamadi: {s}")


# ---------------------------------------------------------- tanimlama (identify)

def _office_ext(body):
    if b"[Content_Types].xml" not in body:
        return None
    if b"word/" in body:
        return "docx"
    if b"xl/" in body:
        return "xlsx"
    if b"ppt/" in body:
        return "pptx"
    return None


def _identify_zip(d):
    i = 0
    while True:
        i = d.find(b"PK\x05\x06", i)          # end of central directory
        if i < 0 or i + 22 > len(d):
            return None
        end = i + 22 + struct.unpack_from("<H", d, i + 20)[0]
        if end <= len(d):
            ext = _office_ext(d[:end])
            return (end, ext, CAT_OFFICE) if ext else None
        i += 4


def _ole_ext(body):
    if b"W\x00o\x00r\x00d\x00D\x00o\x00c\x00u\x00m\x00e\x00n\x00t\x00" in body:
        return "doc"
    if b"W\x00o\x00r\x00k\x00b\x00o\x00o\x00k\x00" in body or \
       b"B\x00o\x00o\x00k\x00" in body:
        return "xls"
    if b"P\x00o\x00w\x00e\x00r\x00P\x00o\x00i\x00n\x00t\x00" in body:
        return "ppt"
    return None


def _identify_ole(d):
    """OLE2 (eski .doc/.xls/.ppt). Boyutu FAT tablosundan hesaplar."""
    if len(d) < 512:
        return None
    shift = struct.unpack_from("<H", d, 0x1E)[0]
    if shift not in (9, 12):
        return None
    ss = 1 << shift
    n_fat = struct.unpack_from("<I", d, 0x2C)[0]
    if n_fat == 0 or n_fat > 109:       # DIFAT zinciri desteklenmiyor
        return None
    difat = struct.unpack_from("<109I", d, 0x4C)
    per = ss // 4
    last = -1
    for k in range(n_fat):
        s = difat[k]
        if s >= 0xFFFFFFFA:
            continue
        off = (s + 1) * ss
        if off + ss > len(d):
            return None                 # pencere henuz yetmiyor
        vals = struct.unpack_from(f"<{per}I", d, off)
        for j in range(per - 1, -1, -1):
            if vals[j] != 0xFFFFFFFF:   # FREE degil -> sektor kullanilmis
                last = max(last, k * per + j)
                break
    if last < 0:
        return None
    end = (last + 2) * ss
    if end > len(d):
        return None
    ext = _ole_ext(d[:end])
    return (end, ext, CAT_OFFICE) if ext else None


def _identify(kind, d):
    """Bulunan baslik icin (bitis_ofseti, uzanti, kategori) dondurur veya None."""
    if kind == "jpg":
        i = d.find(b"\xff\xd9", 3)
        return (i + 2, "jpg", CAT_IMAGE) if i > 0 else None
    if kind == "png":
        i = d.find(b"IEND")
        # "IEND" + 4 bayt CRC
        return (i + 8, "png", CAT_IMAGE) if i >= 4 and i + 8 <= len(d) else None
    if kind == "gif":
        i = d.find(b"\x00\x3b", 6)
        return (i + 2, "gif", CAT_IMAGE) if i > 0 else None
    if kind == "zip":
        return _identify_zip(d)
    if kind == "ole":
        return _identify_ole(d)
    return None


def _carve_one(f, abs_off, kind, max_bytes):
    """Baslik konumundan dosyayi cikarir. (bitis, uzanti, kategori, govde) veya None."""
    if kind == "bmp":
        head = read_at(f, abs_off, 14)
        if len(head) < 14 or head[6:10] != b"\0\0\0\0":
            return None
        size = struct.unpack_from("<I", head, 2)[0]
        if not (14 <= size <= max_bytes):
            return None
        region = read_at(f, abs_off, size)
        if len(region) < size:
            return None
        return (size, "bmp", CAT_IMAGE, region)

    if kind == "zip":
        head = read_at(f, abs_off, 30 + 256)
        if len(head) < 30:
            return None
        nlen = struct.unpack_from("<H", head, 26)[0]
        if head[30:30 + nlen] not in (b"[Content_Types].xml", b"_rels/.rels"):
            return None                 # Office degilse hic okuma

    window = 512 * 1024
    while True:
        want = min(window, max_bytes)
        region = read_at(f, abs_off, want)
        res = _identify(kind, region)
        if res is not None:
            end, ext, cat = res
            return (end, ext, cat, region[:end])
        if len(region) < want or want >= max_bytes:
            return None
        window *= 2                     # bitis bulunamadi, pencereyi buyut


def _save(out_dir, group, ext, cat, abs_off, body, report):
    folder = os.path.join(out_dir, cat, ext) if group else out_dir
    os.makedirs(folder, exist_ok=True)
    name = f"{abs_off:012X}"
    k = 0
    while True:
        fname = f"{name}{'' if k == 0 else '_' + str(k)}.{ext}"
        try:
            with open(os.path.join(folder, fname), "xb") as w:
                w.write(body)
            break
        except FileExistsError:
            k += 1
    report.counts[ext] = report.counts.get(ext, 0) + 1
    report.total_bytes += len(body)


# ------------------------------------------------------------- ana tarama

def _carve_target(path, opts, active, out_dir, report, seen, progress, cancel):
    max_bytes = opts.max_size_mb * 1024 * 1024
    min_bytes = opts.min_size_kb * 1024
    try:
        f = open(path, "rb", buffering=0)
    except OSError as e:
        report.errors.append(f"{path}: {e}")
        return
    with f:
        try:
            total = f.seek(0, os.SEEK_END)
        except OSError:
            total = None
        pos = 0
        next_free = 0
        while not cancel.is_set():
            try:
                data = read_at(f, pos, CHUNK + OVERLAP)
            except OSError as e:
                report.errors.append(f"{path} @ 0x{pos:X}: {e}")
                if len(report.errors) > 1000:
                    break
                pos += CHUNK            # bozuk bolgeyi atla
                continue
            if not data:
                break

            hits = []
            for pat, kind, _ in active:
                i = data.find(pat)
                while 0 <= i < CHUNK:
                    hits.append((i, kind))
                    i = data.find(pat, i + 1)
            hits.sort()

            for i, kind in hits:
                if cancel.is_set():
                    break
                abs_off = pos + i
                if abs_off < next_free:
                    continue            # onceki dosyanin icinde
                try:
                    found = _carve_one(f, abs_off, kind, max_bytes)
                except OSError:
                    continue
                if found is None:
                    continue
                end, ext, cat, body = found
                next_free = abs_off + end
                if ext not in opts.exts or len(body) < min_bytes:
                    continue
                if opts.skip_duplicates:
                    digest = hashlib.sha256(body).digest()
                    if digest in seen:
                        report.duplicates += 1
                        continue
                    seen.add(digest)
                _save(out_dir, opts.group_by_type, ext, cat, abs_off, body, report)
                progress(f"Bulundu: {ext.upper()} @ 0x{abs_off:X} "
                         f"({len(body) // 1024} KB)", None)

            pos = max(pos + CHUNK, _align_up(next_free))
            if total:
                progress("Taraniyor...", min(pos / total, 1.0))


def run_recovery(source, opts, progress=None, cancel=None):
    """source: surucu harfi ("C:"), dosya (imaj) veya klasor yolu.

    progress(msg, frac): frac None ise mesaj loga yazilir, sayi ise ilerleme cubugu.
    cancel: threading.Event; set edilirse tarama durur.
    """
    progress = progress or (lambda msg, frac=None: None)
    cancel = cancel or threading.Event()
    if not opts.exts:
        raise ValueError("En az bir dosya turu secin.")

    out_dir = os.path.abspath(opts.out_dir)
    os.makedirs(out_dir, exist_ok=True)
    targets = _resolve_targets(source, out_dir)   # hedef/kaynak kontrolu burada

    report = Report()
    seen = set()   # NTFS ve carving ayni icerigi iki kez yazmasin

    if opts.ntfs:
        if _is_folder(source):
            report.notes.append("NTFS taramasi sadece surucu veya disk imaji icin; atlandi.")
        else:
            import kurtar_ntfs
            progress("NTFS dosya sistemi taranıyor...", None)
            kurtar_ntfs.scan(targets[0], opts, report, progress, cancel, seen)

    if opts.carve and not cancel.is_set():
        active = [(pat, kind, need) for pat, kind, need in SIGNATURES
                  if need & opts.exts]
        for n, path in enumerate(targets, 1):
            if cancel.is_set():
                break
            progress(f"[{n}/{len(targets)}] Taraniyor: {path}", None)
            _carve_target(path, opts, active, out_dir, report, seen, progress, cancel)

    progress("Iptal edildi." if cancel.is_set() else "Tarama bitti.", 1.0)
    return report
