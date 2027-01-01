"""NTFS kurtarma testleri: sentetik bir NTFS birimi uretilir.
Calistirma: python -m unittest test_ntfs -v
"""

import hashlib
import os
import random
import struct
import tempfile
import unittest

import kurtar_core as core
import kurtar_ntfs as ntfs
from test_kurtar import make_bmp, make_jpg

CS = 4096          # kume boyu
BPS = 512
RS = 1024          # MFT kayit boyu
TOTAL_CLUSTERS = 64
MFT_LCN = 4
MFT_RECORDS = 32   # 32 KB = 8 kume (4..11)
BITMAP_LCN = 12


def sbytes(v):
    n = 1
    while not (-(1 << (8 * n - 1)) <= v < (1 << (8 * n - 1))):
        n += 1
    return n


def ubytes(v):
    n = 1
    while v >= (1 << (8 * n)):
        n += 1
    return n


def enc_runs(runs):
    out = bytearray()
    prev = 0
    for lcn, n in runs:
        ln = n.to_bytes(ubytes(n), "little")
        d = lcn - prev
        prev = lcn
        off = d.to_bytes(sbytes(d), "little", signed=True)
        out.append((len(off) << 4) | len(ln))
        out += ln + off
    out.append(0)
    return bytes(out)


def attr_resident(typ, content):
    alen = (24 + len(content) + 7) // 8 * 8
    a = bytearray(alen)
    struct.pack_into("<II", a, 0, typ, alen)
    struct.pack_into("<IH", a, 16, len(content), 24)
    a[24:24 + len(content)] = content
    return bytes(a)


def attr_nonres(typ, runs, real):
    rl = enc_runs(runs)
    alen = (64 + len(rl) + 7) // 8 * 8
    a = bytearray(alen)
    struct.pack_into("<II", a, 0, typ, alen)
    a[8] = 1
    struct.pack_into("<H", a, 32, 64)
    alloc = sum(n for _, n in runs) * CS
    struct.pack_into("<qqq", a, 40, alloc, real, real)
    a[64:64 + len(rl)] = rl
    return bytes(a)


def fn_attr(parent, parent_seq, name, ns=1):
    nb = name.encode("utf-16-le")
    c = bytearray(66 + len(nb))
    struct.pack_into("<Q", c, 0, parent | (parent_seq << 48))
    c[64] = len(name)
    c[65] = ns
    c[66:] = nb
    return attr_resident(ATTR_FN, bytes(c))


ATTR_FN = 0x30
ATTR_DATA = 0x80


def build_record(seq, in_use, is_dir, attrs):
    rec = bytearray(RS)
    rec[0:4] = b"FILE"
    struct.pack_into("<HH", rec, 4, 0x30, 3)          # USA ofseti, sayisi
    struct.pack_into("<H", rec, 0x10, seq)
    struct.pack_into("<H", rec, 0x14, 0x38)
    struct.pack_into("<H", rec, 0x16, (1 if in_use else 0) | (2 if is_dir else 0))
    off = 0x38
    for a in attrs:
        rec[off:off + len(a)] = a
        off += len(a)
    struct.pack_into("<I", rec, off, 0xFFFFFFFF)
    usn = b"\x01\x00"
    rec[0x30:0x32] = usn
    for i, end in enumerate((512, 1024), start=1):   # sektor sonlari
        rec[0x30 + 2 * i:0x30 + 2 * i + 2] = rec[end - 2:end]
        rec[end - 2:end] = usn
    return bytes(rec)


def build_volume(path):
    vol = bytearray(TOTAL_CLUSTERS * CS)
    boot = bytearray(512)
    boot[3:11] = b"NTFS    "
    struct.pack_into("<H", boot, 0x0B, BPS)
    boot[0x0D] = CS // BPS
    struct.pack_into("<q", boot, 0x30, MFT_LCN)
    struct.pack_into("<b", boot, 0x40, -10)           # 2^10 = 1024
    boot[510:512] = b"\x55\xaa"
    vol[0:512] = boot

    rng = random.Random(7)
    docx_body = os.urandom(0) + _random_docx(rng)     # ~6 KB, parcali yerlesecek
    jpg = make_jpg(900)
    bmp = make_bmp(2000)
    small_jpg = make_jpg(200)                         # residen veri
    aktif = make_jpg(500)

    # veri yerlesimi (kume -> bayt)
    def put(lcn, data):
        vol[lcn * CS:lcn * CS + len(data)] = data

    put(13, jpg)                                      # foto.jpg
    put(14, docx_body[:CS])                           # rapor.docx 1. parca
    put(20, docx_body[CS:])                           # rapor.docx 2. parca
    put(22, bmp)                                      # yetim.bmp
    put(23, make_bmp(1500))                           # gizli.bmp (sonradan uzerine yazildi)
    put(24, aktif)                                    # aktif.jpg (kullanilan)

    recs = {
        0: build_record(1, True, False, [
            fn_attr(5, 5, "$MFT"),
            attr_nonres(ATTR_DATA, [(MFT_LCN, 8)], MFT_RECORDS * RS)]),
        5: build_record(5, True, True, [fn_attr(5, 5, ".")]),
        6: build_record(1, True, False, [
            fn_attr(5, 5, "$Bitmap"),
            attr_nonres(ATTR_DATA, [(BITMAP_LCN, 1)], TOTAL_CLUSTERS // 8)]),
        16: build_record(1, False, False, [
            fn_attr(5, 5, "foto.jpg"),
            attr_nonres(ATTR_DATA, [(13, 1)], len(jpg))]),
        17: build_record(1, False, False, [
            fn_attr(19, 1, "rapor.docx"),
            attr_nonres(ATTR_DATA, [(14, 1), (20, 1)], len(docx_body))]),
        18: build_record(1, False, False, [
            fn_attr(5, 5, "kucuk.jpg"),
            attr_resident(ATTR_DATA, small_jpg)]),
        19: build_record(1, False, True, [                   # silinmis klasor
            fn_attr(5, 5, "Belgeler")]),
        21: build_record(1, False, False, [
            fn_attr(5, 5, "gizli.bmp"),
            attr_nonres(ATTR_DATA, [(23, 1)], 1500)]),
        22: build_record(1, False, False, [                  # ust klasor yeniden kullanilmis
            fn_attr(23, 1, "yetim.bmp"),
            attr_nonres(ATTR_DATA, [(22, 1)], len(bmp))]),
        23: build_record(2, True, True, [fn_attr(5, 5, "Yeni")]),   # farkli sira no
        24: build_record(1, True, False, [                    # aktif dosya: kurtarilmamali
            fn_attr(5, 5, "aktif.jpg"),
            attr_nonres(ATTR_DATA, [(24, 1)], len(aktif))]),
    }
    # silinmis klasor "Belgeler" dosyanin gercek ust klasoru (seq=1)
    recs[19] = build_record(1, False, True, [fn_attr(5, 5, "Belgeler")])

    for idx, rec in recs.items():
        off = MFT_LCN * CS + idx * RS
        vol[off:off + RS] = rec

    # $Bitmap: 0 boot, MFT 4..11, bitmap 12, 23 (ustune yazildi), 24 (aktif) dolu
    bits = bytearray(TOTAL_CLUSTERS // 8)
    for c in list(range(0, 12)) + [BITMAP_LCN, 23, 24]:
        bits[c >> 3] |= 1 << (c & 7)
    vol[BITMAP_LCN * CS:BITMAP_LCN * CS + len(bits)] = bits

    with open(path, "wb") as f:
        f.write(vol)
    return docx_body, jpg, bmp, small_jpg


def _random_docx(rng):
    """Sikistirilmemis, gercek bir ZIP(OOXML) icerigi (yaklasik 6 KB)."""
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml",
                   bytes(rng.getrandbits(8) for _ in range(6000)))
    return buf.getvalue()


class NtfsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.vol = os.path.join(self.root, "vol.img")
        self.docx, self.jpg, self.bmp, self.small_jpg = build_volume(self.vol)
        self.out = os.path.join(self.root, "out")

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self):
        opts = core.Options(out_dir=self.out, min_size_kb=0, ntfs=True, carve=False)
        return core.run_recovery(self.vol, opts)

    def _read(self, *parts):
        with open(os.path.join(self.out, "NTFS", *parts), "rb") as f:
            return f.read()

    def test_boot_and_record_parse(self):
        with open(self.vol, "rb") as f:
            boot = ntfs.parse_boot(f)
        self.assertEqual((boot.bps, boot.cs, boot.mft_lcn, boot.rs),
                         (BPS, CS, MFT_LCN, RS))

    def test_runlist_decoding_handles_fragments(self):
        runs = ntfs.decode_runs(enc_runs([(14, 1), (20, 1)]))
        self.assertEqual(runs, [(14, 1), (20, 1)])

    def test_recovers_root_deleted_file_with_name(self):
        rep = self._run()
        self.assertEqual(self._read("foto.jpg"), self.jpg)
        self.assertGreaterEqual(rep.counts.get("jpg", 0), 1)

    def test_fragmented_file_is_reassembled(self):
        self._run()
        self.assertEqual(self._read("Belgeler", "rapor.docx"), self.docx)

    def test_resident_data_recovered(self):
        self._run()
        self.assertEqual(self._read("kucuk.jpg"), self.small_jpg)

    def test_orphan_parent_goes_to_unknown_folder(self):
        self._run()
        self.assertEqual(self._read("_bilinmeyen", "yetim.bmp"), self.bmp)

    def test_active_file_not_recovered(self):
        self._run()
        self.assertFalse(os.path.exists(os.path.join(self.out, "NTFS", "aktif.jpg")))

    def test_overwritten_clusters_reported(self):
        rep = self._run()
        self.assertTrue(any("uzerine yazilmis" in n for n in rep.notes), rep.notes)
        self.assertTrue(os.path.exists(os.path.join(self.out, "NTFS", "gizli.bmp")))

    def test_compressed_attribute_is_flagged(self):
        a = bytearray(attr_nonres(ATTR_DATA, [(22, 1)], 100))
        struct.pack_into("<H", a, 12, 0x0001)          # sikistirilmis
        rec = build_record(1, False, False, [fn_attr(5, 5, "sikli.doc"), bytes(a)])
        info = ntfs.parse_record(rec, BPS)
        self.assertTrue(info["data"]["protected"])

    def test_ntfs_skipped_for_folder_source(self):
        src = os.path.join(self.root, "klasor")
        os.makedirs(src)
        opts = core.Options(out_dir=self.out, min_size_kb=0, ntfs=True, carve=False)
        rep = core.run_recovery(src, opts)
        self.assertTrue(any("atlandi" in n for n in rep.notes))

    def test_non_ntfs_volume_reports_note(self):
        bad = os.path.join(self.root, "bos.img")
        with open(bad, "wb") as f:
            f.write(b"\x00" * 8192)
        opts = core.Options(out_dir=self.out, min_size_kb=0, ntfs=True, carve=False)
        rep = core.run_recovery(bad, opts)
        self.assertTrue(any("NTFS" in n for n in rep.notes))

    def test_ntfs_and_carving_do_not_duplicate(self):
        # ayni JPEG hem NTFS'te hem ham veride var: tek kopya yazilmali
        opts = core.Options(out_dir=self.out, min_size_kb=0, ntfs=True, carve=True)
        rep = core.run_recovery(self.vol, opts)
        digests = set()
        for dp, _, names in os.walk(self.out):
            for n in names:
                with open(os.path.join(dp, n), "rb") as f:
                    digests.add(hashlib.sha256(f.read()).hexdigest())
        total_files = sum(len(n) for _, _, n in os.walk(self.out))
        self.assertEqual(total_files, len(digests))
        self.assertGreater(rep.duplicates, 0)


if __name__ == "__main__":
    unittest.main()
