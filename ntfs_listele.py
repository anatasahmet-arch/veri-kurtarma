"""Salt okunur NTFS listeleme: hicbir sey yazmaz.

Kullanim (yonetici PowerShell):
    python ntfs_listele.py C:
    python ntfs_listele.py D:
"""

import sys

import kurtar_ntfs as ntfs


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    arg = sys.argv[1].strip().rstrip("\\")
    volume = rf"\\.\{arg[0].upper()}:" if len(arg) == 2 and arg[1] == ":" else arg
    try:
        boot, n_records, rows = ntfs.list_deleted(volume)
    except PermissionError:
        print("Erisim reddedildi. PowerShell'i yonetici olarak acin.")
        return 1
    except (ValueError, OSError) as e:
        print(f"Hata: {e}")
        return 1

    print(f"Birim: {volume}")
    print(f"Sektor={boot.bps} Kume={boot.cs} MFT kumesi={boot.mft_lcn} "
          f"Kayit boyu={boot.rs}")
    print(f"Okunan MFT kaydi: {n_records}")
    print(f"Silinmis dosya kaydi: {len(rows)}")
    print()
    print(f"{'Boyut':>12}  {'Ustune yazilmis':>15}  Yol")
    for path, size, over, prot in rows:
        flag = "SIKISTIRILMIS/SIFRELI" if prot else (f"{over} kume" if over else "-")
        print(f"{size:>12}  {flag:>15}  {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
