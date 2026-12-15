import io
import os
import re
import struct
from pathlib import Path

from PIL import Image, ImageDraw

from opendgus.formats import assets as da


DECOMPILE = Path(__file__).resolve().parents[1] / "vendor" / "decompiled" / "DwinTerminal"


def check(condition, message):
    assert condition, message
    print(f"PASS {message}")


def check_vendor_assets(decompile: Path):
    # Compare CRC with the C# split tables and font offsets with MatFonts.Address.
    source = (decompile / "BizDraw.Utils/CRC16.cs").read_text(encoding="utf-8")
    tables = re.findall(r"new byte\[256\]\s*\{([^}]*)\}", source)
    hi_table, lo_table = [list(map(int, re.findall(r"\d+", table))) for table in tables]

    for sample in (b"", b"123456789", bytes(range(256)) * 4):
        hi = lo = 0xFF
        for byte in sample:
            index = hi ^ byte
            hi, lo = lo ^ hi_table[index], lo_table[index]
        check(bytes([hi, lo]) == da.dwin_crc_bytes(sample), f"CRC matches C# tables (length {len(sample)})")

    source = (decompile / "BizDraw.Objects/MatFonts.cs").read_text(encoding="utf-8")
    table = source.split("Address = new long[61]")[1].split("};")[0]
    offsets = [int(value) for value in re.findall(r"(\d+)L", table)]
    check(offsets == [da.ascii0_offset(width) for width in range(4, 65)], "0# font offsets match C# table")


def check_assets(sample_path: Path):
    check(da.crc16_modbus(b"123456789") == 0x4B37, "CRC-16/MODBUS check value")

    # 3. ICL build / read round trip
    imgs = {}
    im = Image.new('RGB', (800, 480)); d = ImageDraw.Draw(im)
    for i in range(0, 800, 7): d.line((i, 0, 800 - i, 480), fill=(i % 256, (i * 3) % 256, 255 - i % 256))
    imgs[0] = im
    imgs[3] = Image.new('RGB', (33, 17), (10, 200, 30))
    t = Image.new('RGBA', (64, 48), (0, 0, 0, 0)); ImageDraw.Draw(t).ellipse((4, 4, 60, 44), fill=(255, 0, 0, 255)); imgs[5] = t
    g = Image.new('L', (40, 30), 128); imgs[7] = g      # grayscale -> encoder converts to RGB
    jp = {k: da.encode_icl_jpeg(v) for k, v in imgs.items()}
    icl = da.build_icl(jp)
    f = da.read_icl(icl)
    check(f.crc_ok and f.length_field == len(icl) - 8 and f.max_id == 7 and sorted(f.entries) == [0, 3, 5, 7], 'header/crc/length/index')
    for k, e in f.entries.items():
        check(e.offset % 4 == 0 and (e.offset + 10 + e.header_len) % 4 == 0 and (10 + e.header_len + e.data_len) % 4 == 0, 'alignment id=%d' % k)
        j = e.jpeg(); dec = Image.open(io.BytesIO(j)); dec.load()
        check(dec.size == imgs[k].size == (e.width, e.height), 'decode id=%d %s' % (k, dec.size))
        # literal port of IclFileParser.Parse (IclFileParser.cs:55-86)
        a = bytearray(e.raw_header); idx = max(i - 1 for i in range(len(a) - 1, 0, -1) if a[i] == 0xDA and a[i - 1] == 0xFF)
        nd = a[idx + 3] - 12; a[idx + 3] = 12
        cs = bytes(a[:len(a) - nd]) + e.raw_data
        check(cs.rstrip(b'\0') == j.rstrip(b'\0') if nd >= 0 else True, 'matches C# parser output id=%d (pad=%d)' % (k, nd))
        if e.raw_header[-1:] == b'\0' and nd > 0:
            try:
                Image.open(io.BytesIO(e.raw_header + e.raw_data)).load(); raw_ok = True
            except Exception:
                raw_ok = False
            print('     raw padded JPEG decodable by libjpeg without restore: %s' % raw_ok)
    check(f.entries[5].jpeg()[:2] == b'\xff\xd8', 'transparent PNG encoded')
    px = Image.open(io.BytesIO(f.entries[5].jpeg())).convert('RGB').getpixel((0, 0))
    print('     transparent key colour at (0,0) =', px)

    # 4. legacy 32K layout + 16MB boundary padding
    big = Image.effect_noise((700, 400), 100).convert('RGB')
    jb = {0: da.encode_icl_jpeg(big, quality=95, subsampling='4:4:4'), 1: da.encode_icl_jpeg(big, quality=95, subsampling='4:4:4')}
    fid = 63  # file 63 starts at 0xFC0000, 16MB boundary 0x40000 bytes in
    leg = da.build_icl(jb, layout='legacy-32K', file_id=fid)
    fl = da.read_icl(leg)
    check(fl.layout == 'legacy-32K' and min(e.offset for e in fl.entries.values()) >= 0x8000, 'legacy data region starts >= 0x8000')
    check(da.read_icl(da.build_icl(jb, layout='legacy-32K', file_id=32)).entries[0].offset == 0x8000, 'legacy first image at 0x8000 when no boundary')
    print('     file 63: first image moved to offset 0x%X (abs 0x%X)' % (fl.entries[0].offset, 63 * 0x40000 + fl.entries[0].offset))
    for e in fl.entries.values():
        a0 = fid * 0x40000 + e.offset; a1 = a0 + 10 + e.header_len + e.data_len - 1
        check(a0 >> 24 == a1 >> 24, 'legacy id=%d does not straddle 16MB (abs 0x%X..0x%X)' % (e.icon_id, a0, a1))
    check(fl.length_field == 4096 + (len(leg) - 0x8000) - 8, 'legacy length quirk')

    # 5. size limit
    try:
        da.prepare_icl_jpeg(b'\xff\xd8' + b'\xff\xc0\x00\x11\x08\x00\x10\x00\x10\x03' + b'\0' * 300000, 253942); check(False, 'overflow')
    except (OverflowError, ValueError):
        check(True, 'oversize JPEG rejected')

    # 6. glyph indices (DrawRectangle.cs formulas)
    check(da.glyph_index('啊', da.ENC_GB2312) == (1410, False), 'GB2312 B0A1 -> 1410')
    check(da.glyph_index('A', da.ENC_GB2312) == (65, True), 'GB2312 ASCII single-byte')
    check(da.glyph_index('丂', da.ENC_GBK) == (0, False), 'GBK 8140 -> 0')
    check(da.glyph_index('啊', da.ENC_GBK) == ((0xB0 - 0x81) * 190 + 0xA1 - 0x41, False), 'GBK B0A1')
    check(da.glyph_index('　', da.ENC_BIG5) == (0, False), 'BIG5 A140 -> 0')
    check(da.glyph_index('中', da.ENC_UNICODE) == (0x4E2D, False), 'UNICODE')
    lib = da.pack_bitmap([[1, 0, 1] + [0] * 7] + [[0] * 10] * 3, 10, 4)
    check(len(lib) == da.glyph_bytes(10, 4) == 8 and lib[0] == 0xA0, 'glyph packing MSB-first')
    check(da.read_glyph(lib, 0, 10, 4)[0][:3] == [1, 0, 1], 'glyph read back')

    # 7. gray font round trip
    gpx = bytes(range(0, 256, 1))[:16 * 16]
    gf = da.build_gray_font({0x41: (9, gpx)}, 16, 16)
    mw, mh, gl = da.read_gray_font(gf)
    check(len(gf) == struct.unpack('>I', gf[8:12])[0] == da.GRAY_DATA0 + 128 and gl[0x41][0] == 9 and gl[0x41][1][0] == 0x00 and gl[0x41][1][1] == 0x00, 'gray font layout')
    sample_path.write_bytes(icl)


if __name__ == "__main__":
    if DECOMPILE.exists():
        check_vendor_assets(DECOMPILE)
    else:
        print("SKIP C# comparison requires local decompiled DGUS sources")
    temp_dir = Path(os.environ.get("TMPDIR", os.environ.get("TEMP", ".")))
    check_assets(temp_dir / "opendgus_sample_32.icl")
    print("ALL TESTS PASSED")
