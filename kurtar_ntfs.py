"""NTFS dosya sistemi kurtarma (salt okuma).

MFT kayitlarini okur; kullanilmadi (silinmis) isaretli dosyalari bulur, ust
klasor zincirinden ozgun yolu cikarir ve veri kosularini (data runs) takip ederek
icerigi geri yazar. $Bitmap ile uzerine yazilmis kumeleri raporlar.

Sinirlar:
- Kaydin sadece son durumu okunur; MFT kaydi tamamen yeniden kullanildiysa
  dosya bulunamaz (o durumda ham imza taramasi devreye girer).
- Veri kumeleri baska dosya tarafindan yazilmissa icerik bozuk olabilir;
  bu durum raporda belirtilir.
"""

import hashlib
import os
import re
import struct
from dataclasses import dataclass

import kurtar_core as core

MFT_ROOT = 5
MFT_BITMAP = 6
ATTR_FILE_NAME = 0x30
ATTR_DATA = 0x80
FLAG_IN_USE = 0x01
FLAG_DIR = 0x02


@dataclass
class Boot:
    bps: int       # bayt/sektor
    cs: int        # bayt/kume
    mft_lcn: int   # $MFT baslangic kumesi
    rs: int        # MFT kayit boyu


def parse_boot(f):
    b = core.read_at(f, 0, 512)
    if len(b) < 512 or b[3:11] != b"NTFS    ":
        raise ValueError("Birim NTFS degil.")
    bps = struct.unpack_from("<H", b, 0x0B)[0]
    spc = b[0x0D]
    if bps not in (512, 1024, 2048, 4096) or spc == 0:
        raise ValueError("Gecersiz NTFS acilis sektoru.")
    cs = bps * spc
    mft_lcn = struct.unpack_from("<q", b, 0x30)[0]
    cpr = struct.unpack_from("<b", b, 0x40)[0]
    rs = cpr * cs if cpr > 0 else 1 << (-cpr)
    return Boot(bps, cs, mft_lcn, rs)


def decode_runs(buf):
    """Veri kosulari -> [(lcn | None, kume_sayisi)]. None = seyrek (sparse) kosu."""
    runs = []
    i = 0
    lcn = 0
    while i < len(buf) and buf[i] != 0:
        h = buf[i]
        ln_sz, off_sz = h & 0x0F, h >> 4
        i += 1
        if i + ln_sz + off_sz > len(buf):
            break
        n = int.from_bytes(buf[i:i + ln_sz], "little")
        i += ln_sz
        if off_sz == 0:
            runs.append((None, n))
        else:
            lcn += int.from_bytes(buf[i:i + off_sz], "little", signed=True)
            i += off_sz
            runs.append((lcn, n))
        if n == 0:
            break
    return runs


def _take_name(info, c):
    if len(c) < 66:
        return
    parent = struct.unpack_from("<Q", c, 0)[0]
    nlen = c[64]
    ns = c[65]                      # 0 POSIX, 1 Win32, 2 DOS, 3 Win32+DOS
    name = c[66:66 + 2 * nlen].decode("utf-16-le", errors="replace")
    rank = 2 if ns == 2 else 0      # DOS (8.3) adlarini son care kullan
    if info["name"] is None or rank < info["name_rank"]:
        info["name"] = name
        info["name_rank"] = rank
        info["parent"] = (parent & 0xFFFFFFFFFFFF, parent >> 48)


def parse_record(raw, bps):
    """Bir MFT kaydini (fixup uygulanmis) ayristirir. Gecersizse None."""
    if len(raw) < 48 or raw[:4] != b"FILE":
        return None
    usa_off, usa_cnt = struct.unpack_from("<HH", raw, 4)
    rec = bytearray(raw)
    usn = raw[usa_off:usa_off + 2]
    for i in range(1, usa_cnt):
        end = i * bps
        if end > len(rec):
            return None
        if raw[end - 2:end] != usn:
            return None             # bozuk/yarim yazilmis kayit
        rec[end - 2:end] = raw[usa_off + 2 * i:usa_off + 2 * i + 2]

    seq = struct.unpack_from("<H", rec, 0x10)[0]
    attr_off = struct.unpack_from("<H", rec, 0x14)[0]
    flags = struct.unpack_from("<H", rec, 0x16)[0]
    info = {"seq": seq, "in_use": bool(flags & FLAG_IN_USE),
            "is_dir": bool(flags & FLAG_DIR), "name": None,
            "name_rank": 9, "parent": None, "data": None}

    off = attr_off
    while off + 16 <= len(rec):
        typ, alen = struct.unpack_from("<II", rec, off)
        if typ == 0xFFFFFFFF or alen < 16 or off + alen > len(rec):
            break
        nonres = rec[off + 8]
        namelen = rec[off + 9]
        if typ == ATTR_FILE_NAME and not nonres:
            clen, coff = struct.unpack_from("<IH", rec, off + 16)
            _take_name(info, bytes(rec[off + coff:off + coff + clen]))
        elif typ == ATTR_DATA and namelen == 0 and info["data"] is None:
            aflags = struct.unpack_from("<H", rec, off + 12)[0]
            # 0x0001 sikistirilmis, 0x4000 sifreli (EFS): cozmeden yazilamaz
            protected = bool(aflags & 0x4001)
            if nonres:
                real = struct.unpack_from("<Q", rec, off + 48)[0]
                roff = struct.unpack_from("<H", rec, off + 32)[0]
                runs = decode_runs(bytes(rec[off + roff:off + alen]))
                info["data"] = {"runs": runs, "size": real, "protected": protected}
            else:
                clen, coff = struct.unpack_from("<IH", rec, off + 16)
                info["data"] = {"resident": bytes(rec[off + coff:off + coff + clen]),
                                "size": clen, "protected": protected}
        off += alen
    return info


def _stream_runs(f, runs, cs, total, block=core.CHUNK):
    """Kosulari takip ederek 'total' baytlik mantiksal akisi parca parca verir."""
    remaining = total
    for lcn, n in runs:
        if remaining <= 0:
            break
        ln = min(n * cs, remaining)
        pos = None if lcn is None else lcn * cs
        while ln > 0:
            take = min(ln, block)
            if pos is None:
                yield bytes(take)
            else:
                yield core.read_at(f, pos, take)
                pos += take
            ln -= take
            remaining -= take


def iter_mft_records(f, boot):
    raw0 = core.read_at(f, boot.mft_lcn * boot.cs, boot.rs)
    r0 = parse_record(raw0, boot.bps)
    if not r0 or not r0["data"] or "runs" not in r0["data"]:
        raise ValueError("$MFT kaydi okunamadi.")
    total = r0["data"]["size"]
    idx = 0
    leftover = b""
    for chunk in _stream_runs(f, r0["data"]["runs"], boot.cs, total):
        buf = leftover + chunk
        p = 0
        while len(buf) - p >= boot.rs:
            yield idx, parse_record(buf[p:p + boot.rs], boot.bps)
            idx += 1
            p += boot.rs
        leftover = buf[p:]


def _read_bitmap(f, boot, recs):
    r = recs.get(MFT_BITMAP)
    if not r or not r["data"] or "runs" not in r["data"]:
        return None
    size = r["data"]["size"]
    return b"".join(_stream_runs(f, r["data"]["runs"], boot.cs, size))


def _allocated(bitmap, c):
    if bitmap is None:
        return False
    i = c >> 3
    return i < len(bitmap) and bool(bitmap[i] & (1 << (c & 7)))


def _dir_parts(recs, i):
    """Dosyanin ust klasor zincirini (kok haric) dondurur."""
    parts = []
    seen = {i}
    ref = recs[i]["parent"]
    while ref is not None:
        prec, pseq = ref
        if prec == MFT_ROOT:
            break
        if prec in seen:
            parts.append("_dongu")
            break
        seen.add(prec)
        p = recs.get(prec)
        # Ust klasor yeniden kullanildiysa (kayit aktif ve sira no farkli) bilinmiyor
        if p is None or not p["name"] or (p["in_use"] and p["seq"] != pseq):
            parts.append("_bilinmeyen")
            break
        parts.append(p["name"])
        ref = p["parent"]
    parts.reverse()
    return parts


def _extract(f, cs, data, bitmap):
    """Dosya icerigini dondurur. (govde, uzerine_yazilmis_kume_sayisi)."""
    real = data["size"]
    if "resident" in data:
        return data["resident"][:real], 0
    out = bytearray()
    over = 0
    for lcn, n in data["runs"]:
        if len(out) >= real:
            break
        take = min(n * cs, real - len(out))
        if lcn is None:
            out += bytes(take)
            continue
        raw = core.read_at(f, lcn * cs, core._align_up(take))
        out += raw[:take]
        for c in range(lcn, lcn + (take + cs - 1) // cs):
            if _allocated(bitmap, c):
                over += 1
    return bytes(out), over


_SIG = {
    "jpg": [b"\xff\xd8\xff"], "png": [b"\x89PNG"], "gif": [b"GIF8"],
    "bmp": [b"BM"],
    "docx": [b"PK\x03\x04"], "xlsx": [b"PK\x03\x04"], "pptx": [b"PK\x03\x04"],
    "doc": [core.OLE_SIG], "xls": [core.OLE_SIG], "ppt": [core.OLE_SIG],
}
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}


def _safe(name):
    s = _BAD_CHARS.sub("_", name).rstrip(" .")
    if not s:
        return "isimsiz"
    if s.split(".")[0].upper() in _RESERVED:
        s = "_" + s
    return s


def _sig_ok(body, ext):
    sigs = _SIG.get(ext)
    return sigs is None or any(body.startswith(s) for s in sigs)


def _write_unique(folder, name, body):
    os.makedirs(folder, exist_ok=True)
    base, ext = os.path.splitext(name)
    k = 0
    while True:
        fname = name if k == 0 else f"{base} ({k}){ext}"
        try:
            with open(os.path.join(folder, fname), "xb") as w:
                w.write(body)
            return
        except FileExistsError:
            k += 1


def list_deleted(volume):
    """Salt okunur: silinmis dosyalari [(yol, boyut, uzerine_yazilmis_kume, koruma)] olarak dondurur."""
    with open(volume, "rb", buffering=0) as f:
        boot = parse_boot(f)
        recs = {}
        for idx, info in iter_mft_records(f, boot):
            if info is not None:
                recs[idx] = info
        bitmap = _read_bitmap(f, boot, recs)
        rows = []
        for i, r in sorted(recs.items()):
            if r["in_use"] or r["is_dir"] or not r["name"] or not r["data"]:
                continue
            d = r["data"]
            over = 0
            if "runs" in d and not d.get("protected"):
                for lcn, n in d["runs"]:
                    if lcn is None:
                        continue
                    over += sum(1 for c in range(lcn, lcn + n) if _allocated(bitmap, c))
            path = "/".join(_dir_parts(recs, i) + [r["name"]])
            rows.append((path, d["size"], over, bool(d.get("protected"))))
    return boot, len(recs), rows


def scan(volume, opts, report, progress, cancel, seen):
    """Silinmis NTFS dosyalarini 'out/NTFS' altina ozgun adlariyla yazar."""
    max_bytes = opts.max_size_mb * 1024 * 1024
    min_bytes = opts.min_size_kb * 1024
    out_root = os.path.join(os.path.abspath(opts.out_dir), "NTFS")
    with open(volume, "rb", buffering=0) as f:
        try:
            boot = parse_boot(f)
            progress("NTFS: MFT okunuyor...", None)
            recs = {}
            for idx, info in iter_mft_records(f, boot):
                if cancel.is_set():
                    return
                if info is not None:
                    recs[idx] = info
            bitmap = _read_bitmap(f, boot, recs)
        except (ValueError, OSError) as e:
            report.notes.append(f"NTFS taramasi atlandi: {e}")
            return

        cands = [(i, r) for i, r in recs.items()
                 if not r["in_use"] and not r["is_dir"] and r["name"]
                 and r["data"] and r["data"]["size"] > 0]
        progress(f"NTFS: {len(cands)} silinmis dosya kaydi bulundu", None)

        over_files = 0
        sig_bad = 0
        too_big = 0
        protected = 0
        for i, r in cands:
            if cancel.is_set():
                break
            name = r["name"]
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            if ext not in opts.exts:
                continue
            if r["data"].get("protected"):
                protected += 1
                continue
            size = r["data"]["size"]
            if size > max_bytes:
                too_big += 1
                continue
            try:
                body, over = _extract(f, boot.cs, r["data"], bitmap)
            except OSError:
                continue
            if len(body) < min_bytes:
                continue
            if opts.skip_duplicates:
                digest = hashlib.sha256(body).digest()
                if digest in seen:
                    report.duplicates += 1
                    continue
                seen.add(digest)
            if over:
                over_files += 1
            if not _sig_ok(body, ext):
                sig_bad += 1
            parts = [_safe(p) for p in _dir_parts(recs, i)]
            folder = os.path.join(out_root, *parts)
            _write_unique(folder, _safe(name), body)
            report.counts[ext] = report.counts.get(ext, 0) + 1
            report.total_bytes += len(body)
            progress(f"NTFS bulundu: {'/'.join(parts + [name])} ({len(body) // 1024} KB)",
                     None)

    if over_files:
        report.notes.append(f"{over_files} dosyanin verisi uzerine yazilmis olabilir "
                            "(bozuk olabilir).")
    if sig_bad:
        report.notes.append(f"{sig_bad} dosyanin icerigi uzantisiyla uyusmuyor.")
    if too_big:
        report.notes.append(f"{too_big} dosya max boyut siniri nedeniyle atlandi.")
    if protected:
        report.notes.append(f"{protected} dosya sikistirilmis/sifreli (NTFS) oldugu icin "
                            "atlandi; ham tarama bunlari bozuk olarak yazabilir.")
