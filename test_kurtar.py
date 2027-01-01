"""Kurtarma motoru testleri. Calistirma: python -m unittest test_kurtar -v"""

import io
import os
import struct
import tempfile
import unittest
import zipfile

import kurtar_core as core


def make_jpg(n=2000):
    return b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * n + b"\xff\xd9"


def make_png(n=1500):
    return (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + b"\x00" * n +
            b"\x00\x00\x00\x00IEND\xaeB`\x82")


def make_bmp(total=2000):
    head = b"BM" + struct.pack("<I", total) + b"\0\0\0\0" + struct.pack("<I", 54)
    return head + b"\x00" * (total - len(head))


def make_zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            z.writestr(name, data)
    return buf.getvalue()


def make_docx():
    return make_zip([("[Content_Types].xml", b"<Types/>" * 50),
                     ("word/document.xml", b"<w:t>merhaba</w:t>" * 80)])


def make_xlsx():
    return make_zip([("[Content_Types].xml", b"<Types/>" * 50),
                     ("xl/workbook.xml", b"<sheet/>" * 80)])


def make_doc():
    """Minimal OLE2: header + FAT sektoru + 'WordDocument' iceren veri sektoru."""
    header = bytearray(512)
    header[0:8] = core.OLE_SIG
    struct.pack_into("<H", header, 0x1E, 9)      # 512 bayt sektor
    struct.pack_into("<I", header, 0x2C, 1)      # 1 FAT sektoru
    struct.pack_into("<I", header, 0x4C, 0)      # FAT sektoru = 0
    fat = struct.pack("<I", 0xFFFFFFFD) + struct.pack("<I", 0xFFFFFFFE)
    fat += struct.pack("<I", 0xFFFFFFFF) * (128 - 2)
    data = "WordDocument".encode("utf-16-le")
    data += b"\x00" * (512 - len(data))
    return bytes(header) + fat + data


class CarveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _image(self, parts):
        """parts: [(ofset, bayt)]. Geri kalan alan sifir."""
        size = max(off + len(b) for off, b in parts) + 4096
        img = bytearray(size)
        for off, b in parts:
            img[off:off + len(b)] = b
        path = os.path.join(self.root, "disk.img")
        with open(path, "wb") as f:
            f.write(img)
        return path

    def _opts(self, out, exts=None, **kw):
        return core.Options(out_dir=out,
                            exts=exts or (set(core.IMAGE_EXTS) | set(core.OFFICE_EXTS)),
                            min_size_kb=0, **kw)

    def _recovered_bodies(self, out):
        bodies = []
        for dp, _, names in os.walk(out):
            for n in names:
                with open(os.path.join(dp, n), "rb") as f:
                    bodies.append(f.read())
        return bodies

    def test_recovers_all_types_and_skips_duplicate(self):
        jpg, png, bmp = make_jpg(), make_png(), make_bmp()
        docx, xlsx, doc = make_docx(), make_xlsx(), make_doc()
        parts = [
            (10_000, jpg),
            (60_000, png),
            (80_000, bmp),
            (120_000, docx),
            (200_000, xlsx),
            (260_000, doc),
            (400_000, jpg),          # ayni icerik -> atlanmali
        ]
        img = self._image(parts)
        out = os.path.join(self.root, "out")
        rep = core.run_recovery(img, self._opts(out))

        self.assertEqual(rep.counts.get("jpg"), 1)
        self.assertEqual(rep.counts.get("png"), 1)
        self.assertEqual(rep.counts.get("bmp"), 1)
        self.assertEqual(rep.counts.get("docx"), 1)
        self.assertEqual(rep.counts.get("xlsx"), 1)
        self.assertEqual(rep.counts.get("doc"), 1)
        self.assertEqual(rep.duplicates, 1)

        got = sorted(self._recovered_bodies(out))
        want = sorted([jpg, png, bmp, docx, xlsx, doc])
        self.assertEqual(got, want)

    def test_type_filter_excludes_office(self):
        img = self._image([(10_000, make_jpg()), (60_000, make_docx())])
        out = os.path.join(self.root, "out")
        rep = core.run_recovery(img, self._opts(out, exts=set(core.IMAGE_EXTS)))
        self.assertEqual(rep.counts, {"jpg": 1})

    def test_grouping_creates_type_folders(self):
        img = self._image([(10_000, make_jpg()), (60_000, make_docx())])
        out = os.path.join(self.root, "out")
        core.run_recovery(img, self._opts(out))
        self.assertTrue(os.path.isdir(os.path.join(out, "Resim", "jpg")))
        self.assertTrue(os.path.isdir(os.path.join(out, "Office", "docx")))

    def test_flat_output_without_grouping(self):
        img = self._image([(10_000, make_jpg())])
        out = os.path.join(self.root, "out")
        core.run_recovery(img, self._opts(out, group_by_type=False))
        self.assertEqual(len(os.listdir(out)), 1)

    def test_folder_source_skips_output_inside_it(self):
        src = os.path.join(self.root, "src")
        os.makedirs(src)
        with open(os.path.join(src, "dump.bin"), "wb") as f:
            f.write(b"\x00" * 5000 + make_jpg() + b"\x00" * 5000)
        out = os.path.join(src, "Kurtarilan")          # kaynagin icinde
        rep = core.run_recovery(src, self._opts(out))
        self.assertEqual(rep.counts, {"jpg": 1})
        # cikti klasoru tekrar taranmadi: hala tek jpg var
        self.assertEqual(len(self._recovered_bodies(out)), 1)

    def test_raw_device_style_reads_are_sector_aligned(self):
        """Ham surucu (\\\\.\\C:) gibi davran: hizasiz/sektor disi okuma Errno 22 verir."""
        import io

        class SectorOnly(io.BytesIO):
            def seek(self, pos, whence=0):
                if pos % core.SECTOR:
                    raise OSError(22, "Invalid argument")
                return super().seek(pos, whence)

            def read(self, n=-1):
                if n is None or n < 0 or n % core.SECTOR:
                    raise OSError(22, "Invalid argument")
                return super().read(n)

        data = bytearray(3 * 1024 * 1024)
        data[1_000_003:1_000_003 + len(make_jpg(3000))] = make_jpg(3000)
        dev = SectorOnly(bytes(data))
        found = core._carve_one(dev, 1_000_003, "jpg", 10 * 1024 * 1024)
        self.assertIsNotNone(found)
        self.assertEqual(found[1], "jpg")
        self.assertEqual(len(core.read_at(dev, 1_000_003, 100)), 100)

    def test_drive_letter_is_not_treated_as_folder(self):
        self.assertFalse(core._is_folder("C:"))
        self.assertFalse(core._is_folder("C:\\"))

    def test_cancel_stops_scan(self):
        import threading
        img = self._image([(10_000, make_jpg())])
        out = os.path.join(self.root, "out")
        ev = threading.Event()
        ev.set()
        rep = core.run_recovery(img, self._opts(out), cancel=ev)
        self.assertEqual(rep.total, 0)

    def test_drive_target_refused_when_output_on_same_drive(self):
        drive = os.path.splitdrive(os.path.abspath(self.root))[0]
        if not drive:
            self.skipTest("surucu harfi yok")
        out = os.path.join(drive + os.sep, "kurtarma_test_cikti")
        with self.assertRaises(ValueError):
            core._resolve_targets(drive, out)


if __name__ == "__main__":
    unittest.main()
