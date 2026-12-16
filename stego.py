#!/usr/bin/env python3
import argparse
import gzip
import io
import json
import mimetypes
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
import wave
import webbrowser
import zipfile
import zlib
from pathlib import Path

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg", ".aiff", ".aif", ".m4a"}
DOC_EXTS = {".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"}
DEFAULT_FLAG_RE = r"(?:flag|ctf|cyberquest)\{[a-zA-Z0-9_\-!@#$%^&*()+=\[\]:;\"'<>,.?/\\|~`]+\}"
ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


class C:
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    RED = "\033[91m"
    CYAN = "\033[96m"
    BOLD = "\033[1m"
    RESET = "\033[0m"


def info(msg: str) -> None:
    print(f"{C.CYAN}[*]{C.RESET} {msg}")


def ok(msg: str) -> None:
    print(f"{C.GREEN}[✔]{C.RESET} {msg}")


def warn(msg: str) -> None:
    print(f"{C.YELLOW}[!]{C.RESET} {msg}")


def err(msg: str) -> None:
    print(f"{C.RED}[✖]{C.RESET} {msg}", file=sys.stderr)


def clean_text(text: str) -> str:
    text = ANSI_ESCAPE_RE.sub("", text)
    lines = [line.split("\r")[-1] for line in text.splitlines()]
    return "\n".join(line for line in lines if line.strip()).strip()


def resolve_cpt_command() -> tuple[list[str] | None, str]:
    """Ищет cpt через интерактивный шелл (алиас), PATH или соседний файл cpt.py."""
    shell = os.environ.get("SHELL") or ("/bin/zsh" if sys.platform == "darwin" else "/bin/bash")
    try:
        res = subprocess.run(
            [shell, "-ic", "whence -v cpt 2>/dev/null || type cpt 2>/dev/null"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        )
        out = clean_text(res.stdout)
        if out and "not found" not in out.lower():
            m_alias = re.search(r"alias\s+(?:for\s+|to\s+|=)['\"]?(.+?)['\"]?$", out)
            if m_alias:
                cmd_parts = shlex.split(m_alias.group(1))
                return cmd_parts, f"алиас шелла ({m_alias.group(1)})"
            bin_path = shutil.which("cpt")
            if bin_path:
                return [bin_path], f"PATH ({bin_path})"
    except Exception:
        pass

    bin_path = shutil.which("cpt")
    if bin_path:
        return [bin_path], f"PATH ({bin_path})"

    local_cpt = Path(__file__).resolve().with_name("cpt.py")
    if local_cpt.is_file():
        return [sys.executable, str(local_cpt)], f"рядом со скриптом ({local_cpt})"

    return None, ""


def check_dependencies() -> None:
    """Проверяет опциональные CLI-утилиты и алиас cpt."""
    tools = {
        "exiftool": "brew install exiftool (доп. к встроенному EXIF-парсеру)",
        "binwalk": "brew install binwalk (доп. к встроенному сигнатурному сканеру)",
        "zsteg": "gem install zsteg (LSB для PNG/BMP)",
        "steghide": "brew install steghide (стего в JPEG/WAV)",
        "sox": "brew install sox (спектрограммы аудио)",
        "ffmpeg": "brew install ffmpeg (раскадровка GIF)",
    }
    print(f"\n{C.BOLD}=== ПРОВЕРКА ЗАВИСИМОСТЕЙ STEGO CLI v3.0 ==={C.RESET}")
    ok("Pure-Python модули: PNG-чанки/CRC32, EXIF/XMP/COM, Mini-Binwalk, PDF-zlib, WAV-LSB -> АКТИВНЫ")

    cpt_cmd, cpt_desc = resolve_cpt_command()
    if cpt_cmd:
        try:
            test = subprocess.run(cpt_cmd + ["-h"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3)
            if test.returncode == 0:
                ok(f"{'cpt':<10} -> работает через {cpt_desc}")
            else:
                warn(f"{'cpt':<10} -> найден ({cpt_desc}), но вернул код {test.returncode}")
        except Exception as e:
            warn(f"{'cpt':<10} -> ошибка запуска ({e})")
    else:
        warn(f"{'cpt':<10} -> НЕ НАЙДЕН (python3 cpt.py --install-alias)")

    for tool, install_hint in tools.items():
        path = shutil.which(tool)
        if path:
            ok(f"{tool:<10} -> найден ({path})")
        else:
            warn(f"{tool:<10} -> не установлен ({install_hint})")


def install_shell_alias(alias_name: str) -> None:
    """Автоматически добавляет alias в ~/.zshrc или ~/.bashrc."""
    script_path = Path(__file__).resolve()
    python_bin = Path(sys.executable).resolve()
    alias_line = f'alias {alias_name}="{python_bin} {script_path}"'

    shell = os.environ.get("SHELL", "")
    rc_file = Path.home() / (".zshrc" if ("zsh" in shell or sys.platform == "darwin") else ".bashrc")

    existing = rc_file.read_text(encoding="utf-8") if rc_file.exists() else ""
    if f"alias {alias_name}=" in existing:
        info(f"Алиас '{alias_name}' уже прописан в {rc_file}.")
        return

    with rc_file.open("a", encoding="utf-8") as f:
        f.write(f"\n# Stego CLI alias\n{alias_line}\n")

    ok(f"Алиас добавлен в {rc_file}:\n    {alias_line}")
    info(f"Примените сейчас: source {rc_file}")


def run_cmd_to_report(cmd: list[str], title: str, report: list[str], cwd: Path | None = None, optional: bool = False) -> str:
    section_header = f"\n{'=' * 20} {title} {'=' * 20}\n"
    if not shutil.which(cmd[0]):
        if not optional:
            report.append(section_header + f"[!] Утилита '{cmd[0]}' не найдена в PATH — шаг пропущен.")
        return ""

    info(f"Выполняю {title}...")
    res = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    output = clean_text(res.stdout) or "[пусто]"
    report.append(section_header + output)
    return output


def scan_for_flags(text: str, flag_pattern: re.Pattern[str], found_flags: set[str]) -> None:
    for match in flag_pattern.finditer(text):
        flag = match.group(0)
        if flag not in found_flags:
            found_flags.add(flag)
            print(f"\n{C.GREEN}{C.BOLD}[🔥 НАЙДЕН ФЛАГ]: {flag}{C.RESET}\n")


def run_cpt_magic_on_blob(blob: bytes, source_label: str, flag_regex: str) -> str:
    cpt_cmd, _ = resolve_cpt_command()
    if not cpt_cmd:
        return ""
    try:
        res = subprocess.run(
            cpt_cmd + ["magic", "-g", flag_regex],
            input=blob,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        out = clean_text(res.stdout.decode("utf-8", errors="replace"))
        if "НАЙДЕНО СОВПАДЕНИЕ С ФЛАГОМ" in out or "Топ-" in out:
            info(f"CPT Magic проанализировал '{source_label}' и нашёл интересные ветки!")
            return f"--- CPT MAGIC ({source_label}) ---\n{out}\n"
    except Exception:
        pass
    return ""
# ==========================================
# PURE-PYTHON МЕТАДАННЫЕ (EXIF / JPEG / PNG)
# ==========================================

EXIF_TAGS = {
    0x010E: "ImageDescription",
    0x010F: "Make",
    0x0110: "Model",
    0x0112: "Orientation",
    0x0131: "Software",
    0x0132: "DateTime",
    0x013B: "Artist",
    0x0213: "YCbCrPositioning",
    0x8298: "Copyright",
    0x8769: "ExifIFDPointer",
    0x8825: "GPSInfoIFDPointer",
    0x9000: "ExifVersion",
    0x9003: "DateTimeOriginal",
    0x9004: "DateTimeDigitized",
    0x9286: "UserComment",
    0xA002: "PixelXDimension",
    0xA003: "PixelYDimension",
    0xA420: "ImageUniqueID",
    0xA430: "CameraOwnerName",
    0xA431: "BodySerialNumber",
    0xA432: "LensSpecification",
    0xA433: "LensMake",
    0xA434: "LensModel",
    0x9C9B: "XPTitle",
    0x9C9C: "XPComment",
    0x9C9D: "XPAuthor",
    0x9C9E: "XPKeywords",
    0x9C9F: "XPSubject",
}

TIFF_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8}


def parse_tiff_exif(tiff_data: bytes) -> list[str]:
    """Разбирает TIFF/EXIF заголовок и извлекает все IFD-теги на чистом Python."""
    if len(tiff_data) < 8:
        return []
    endian = "<" if tiff_data[:2] == b"II" else (">" if tiff_data[:2] == b"MM" else "")
    if not endian:
        return []
    magic = struct.unpack(endian + "H", tiff_data[2:4])[0]
    if magic != 42:
        return []

    first_ifd = struct.unpack(endian + "I", tiff_data[4:8])[0]
    results: list[str] = []
    visited_ifds: set[int] = set()

    def read_ifd(offset: int, prefix: str = "") -> None:
        if offset in visited_ifds or offset <= 0 or offset + 2 > len(tiff_data):
            return
        visited_ifds.add(offset)
        num_entries = struct.unpack(endian + "H", tiff_data[offset:offset + 2])[0]
        pos = offset + 2

        for _ in range(num_entries):
            if pos + 12 > len(tiff_data):
                break
            tag, ftype, count, val_raw = struct.unpack(endian + "HHII", tiff_data[pos:pos + 12])
            val_bytes_field = tiff_data[pos + 8:pos + 12]
            pos += 12

            tag_name = EXIF_TAGS.get(tag, f"Tag_0x{tag:04X}")
            unit_size = TIFF_TYPE_SIZES.get(ftype, 1)
            total_bytes = unit_size * count

            if total_bytes <= 4:
                raw_val = val_bytes_field[:total_bytes]
            else:
                if val_raw + total_bytes > len(tiff_data):
                    continue
                raw_val = tiff_data[val_raw:val_raw + total_bytes]

            if tag in (0x8769, 0x8825) and total_bytes >= 4:
                sub_offset = struct.unpack(endian + "I", raw_val[:4])[0]
                read_ifd(sub_offset, "GPS." if tag == 0x8825 else "")
                continue

            if tag in (0x9C9B, 0x9C9C, 0x9C9D, 0x9C9E, 0x9C9F):
                decoded = raw_val.decode("utf-16le", errors="replace").rstrip("\x00")
                results.append(f"{prefix}{tag_name}: {decoded}")
            elif ftype == 2:  # ASCII
                decoded = raw_val.decode("utf-8", errors="replace").rstrip("\x00").strip()
                if decoded:
                    results.append(f"{prefix}{tag_name}: {decoded}")
            elif tag == 0x9286:  # UserComment
                body = raw_val[8:] if raw_val.startswith((b"ASCII\x00\x00\x00", b"UNICODE\x00")) else raw_val
                decoded = body.decode("utf-8", errors="replace").rstrip("\x00").strip()
                if decoded:
                    results.append(f"{prefix}{tag_name}: {decoded}")
            elif ftype == 3 and count == 1:
                results.append(f"{prefix}{tag_name}: {struct.unpack(endian + 'H', raw_val[:2])[0]}")
            elif ftype == 4 and count == 1:
                results.append(f"{prefix}{tag_name}: {struct.unpack(endian + 'I', raw_val[:4])[0]}")
            elif ftype in (5, 10) and count >= 1:
                fmt = endian + ("II" if ftype == 5 else "ii")
                rats = []
                for idx in range(min(count, 4)):
                    num, den = struct.unpack(fmt, raw_val[idx * 8:(idx + 1) * 8])
                    rats.append(f"{num}/{den}" if den else str(num))
                results.append(f"{prefix}{tag_name}: {', '.join(rats)}")

        if pos + 4 <= len(tiff_data):
            next_ifd = struct.unpack(endian + "I", tiff_data[pos:pos + 4])[0]
            if next_ifd:
                read_ifd(next_ifd, "IFD1.")

    read_ifd(first_ifd)
    return results


def parse_jpeg_metadata(data: bytes) -> list[str]:
    """Извлекает EXIF, XMP и JPEG-комментарии (COM) из JPEG на чистом Python."""
    if not data.startswith(b"\xff\xd8"):
        return []
    out: list[str] = []
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            break
        marker = data[pos + 1]
        if marker in (0xD9, 0xDA):  # EOI или начало сжатого потока SOS
            break
        seg_len = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        seg_data = data[pos + 4:pos + 2 + seg_len]
        pos += 2 + seg_len

        if marker == 0xFE:  # COM (Comment)
            comment = seg_data.decode("utf-8", errors="replace").strip()
            out.append(f"[JPEG Comment (COM)]: {comment}")
        elif marker == 0xE1:  # APP1 (EXIF или XMP)
            if seg_data.startswith(b"Exif\x00\x00"):
                exif_tags = parse_tiff_exif(seg_data[6:])
                out.extend(exif_tags)
            elif seg_data.startswith(b"http://adobe.com"):
                xmp_xml = seg_data.split(b"\x00", 1)[1].decode("utf-8", errors="replace")
                clean_xmp = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", xmp_xml)).strip()
                out.append(f"[XMP Metadata]: {clean_xmp[:1500]}")
    return out


def inspect_png_chunks(data: bytes, filepath: Path, out_dir: Path, report: list[str]) -> None:
    """Полный Pure-Python инспектор чанков PNG: CRC32, tEXt/zTXt/iTXt, eXIf и авто-ремонт высоты."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return

    info("Анализирую структуру чанков PNG (Pure-Python)...")
    section_header = f"\n{'=' * 20} PNG CHUNKS & METADATA (Pure-Python) {'=' * 20}\n"
    standard_chunks = {"IHDR", "PLTE", "IDAT", "IEND", "tRNS", "gAMA", "cHRM", "sRGB", "iCCP", "tEXt", "zTXt", "iTXt", "bKGD", "pHYs", "sBIT", "sPLT", "hIST", "tIME", "eXIf"}

    pos = 8
    lines: list[str] = []
    ihdr_broken = False

    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype_bytes = data[pos + 4:pos + 8]
        ctype = ctype_bytes.decode("latin1")
        if pos + 12 + length > len(data):
            lines.append(f"[!] Чанк '{ctype}' на смещении {hex(pos)} обрезан (ожидалось {length} байт).")
            break

        cdata = data[pos + 8:pos + 8 + length]
        expected_crc = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]
        actual_crc = zlib.crc32(ctype_bytes + cdata) & 0xFFFFFFFF
        crc_ok = expected_crc == actual_crc

        status = "OK" if crc_ok else f"CRC MISMATCH (ожидалось {hex(expected_crc)}, по факту {hex(actual_crc)})"
        custom_mark = " [НЕСТАНДАРТНЫЙ ЧАНК!]" if ctype not in standard_chunks else ""
        if ctype != "IDAT" or not crc_ok:
            lines.append(f"  [{hex(pos)}] {ctype} (len={length}) -> {status}{custom_mark}")

        if ctype == "IHDR" and len(cdata) >= 13:
            w, h, bit_depth, color_type = struct.unpack(">IIBB", cdata[:10])
            lines.append(f"      Размеры: {w}x{h} | BitDepth: {bit_depth} | ColorType: {color_type}")
            if not crc_ok:
                ihdr_broken = True

        elif ctype == "tEXt" and b"\x00" in cdata:
            k, v = cdata.split(b"\x00", 1)
            lines.append(f"      [tEXt] {k.decode('latin1')}: {v.decode('utf-8', errors='replace')}")

        elif ctype == "zTXt" and b"\x00" in cdata:
            k, rest = cdata.split(b"\x00", 1)
            if len(rest) > 1:
                try:
                    decompressed = zlib.decompress(rest[1:]).decode("utf-8", errors="replace")
                    lines.append(f"      [zTXt] {k.decode('latin1')}: {decompressed}")
                except Exception as e:
                    lines.append(f"      [zTXt] {k.decode('latin1')}: [ошибка распаковки: {e}]")

        elif ctype == "iTXt":
            parts = cdata.split(b"\x00", 5)
            if len(parts) == 6:
                k, comp_flag, _, _, _, text_bytes = parts
                if comp_flag == b"\x01":
                    try:
                        text_bytes = zlib.decompress(text_bytes)
                    except Exception:
                        pass
                lines.append(f"      [iTXt] {k.decode('utf-8', errors='replace')}: {text_bytes.decode('utf-8', errors='replace')}")

        elif ctype == "eXIf":
            exif_tags = parse_tiff_exif(cdata)
            for t in exif_tags:
                lines.append(f"      [eXIf] {t}")

        pos += 12 + length
        if ctype == "IEND":
            break

    report.append(section_header + "\n".join(lines))

    if ihdr_broken and len(data) >= 33:
        warn("CRC32 в PNG IHDR не сходится! Запускаю подбор высоты...")
        ihdr_chunk = data[12:29]
        expected_crc = struct.unpack(">I", data[29:33])[0]
        orig_w, orig_h = struct.unpack(">II", ihdr_chunk[4:12])
        tail_bytes = ihdr_chunk[12:17]
        for h in range(1, 10000):
            candidate = b"IHDR" + struct.pack(">II", orig_w, h) + tail_bytes
            if (zlib.crc32(candidate) & 0xFFFFFFFF) == expected_crc:
                fixed_path = out_dir / f"{filepath.stem}_fixed.png"
                fixed_path.write_bytes(data[:12] + candidate + data[29:])
                msg = f"[✔] Высота PNG восстановлена: {orig_h}px -> {h}px! Сохранено: {fixed_path}"
                ok(msg)
                report.append(f"\n{'=' * 20} PNG HEIGHT FIXED {'=' * 20}\n{msg}")
                break
# ==========================================
# TRAILING DATA, BINWALK / CARVER И ДОКУМЕНТЫ
# ==========================================

MAGIC_SIGNATURES: list[tuple[bytes, str, str]] = [
    (b"PK\x03\x04", "ZIP archive / Office Doc", ".zip"),
    (b"\x1f\x8b\x08", "GZIP compressed data", ".gz"),
    (b"BZh", "BZIP2 compressed data", ".bz2"),
    (b"7z\xbc\xaf\x27\x1c", "7-Zip archive", ".7z"),
    (b"Rar!\x1a\x07", "RAR archive", ".rar"),
    (b"\x89PNG\r\n\x1a\n", "PNG image", ".png"),
    (b"\xff\xd8\xff", "JPEG image", ".jpg"),
    (b"GIF89a", "GIF image", ".gif"),
    (b"%PDF-", "PDF document", ".pdf"),
    (b"\x7fELF", "ELF executable", ".elf"),
    (b"SQLite format 3\x00", "SQLite database", ".sqlite"),
]


def scan_embedded_files_py(data: bytes, out_dir: Path, extract: bool, report: list[str]) -> None:
    """Pure-Python аналог binwalk: ищет вложенные сигнатуры и при -e вырезает/распаковывает их."""
    info("Запускаю встроенный сигнатурный сканер (Pure-Python Mini-Binwalk)...")
    section_header = f"\n{'=' * 20} SIGNATURE SCANNER (Pure-Python) {'=' * 20}\n"
    hits: list[tuple[int, str, str]] = []

    for sig, desc, ext in MAGIC_SIGNATURES:
        start = 1  # пропускаем смещение 0 (сам контейнер)
        while True:
            idx = data.find(sig, start)
            if idx == -1:
                break
            hits.append((idx, desc, ext))
            start = idx + len(sig)

    hits.sort(key=lambda x: x[0])
    if not hits:
        report.append(section_header + "[*] Вложенных сигнатур внутри файла не обнаружено.")
        return

    lines = [f"  [{hex(off)}] {desc}" for off, desc, _ in hits]
    if extract:
        carved_dir = out_dir / "extracted_py"
        carved_dir.mkdir(parents=True, exist_ok=True)
        for off, desc, ext in hits[:20]:  # лимит 20 находок от случайных совпадений
            carved_path = carved_dir / f"offset_{off:08x}{ext}"
            slice_bytes = data[off:]
            carved_path.write_bytes(slice_bytes)
            if ext == ".zip" and zipfile.is_zipfile(io.BytesIO(slice_bytes)):
                unzip_dir = carved_dir / f"unzipped_{off:08x}"
                unzip_dir.mkdir(exist_ok=True)
                try:
                    with zipfile.ZipFile(io.BytesIO(slice_bytes)) as zf:
                        zf.extractall(unzip_dir)
                    lines.append(f"      [✔] ZIP распакован в: {unzip_dir}")
                except Exception as e:
                    lines.append(f"      [!] Ошибка распаковки ZIP: {e}")
            elif ext == ".gz":
                try:
                    dec = gzip.decompress(slice_bytes)
                    gz_out = carved_dir / f"gunzipped_{off:08x}.bin"
                    gz_out.write_bytes(dec)
                    lines.append(f"      [✔] GZIP распакован в: {gz_out}")
                except Exception:
                    pass
        ok(f"Вырезанные вложения сохранены в: {carved_dir}")

    report.append(section_header + "\n".join(lines))


def check_trailing_data(data: bytes, out_dir: Path, report: list[str], flag_regex: str) -> None:
    """Проверяет скрытые данные после EOF и сохраняет их в trailing.bin."""
    info("Проверяю данные после конца файла (Trailing Data)...")
    section_header = f"\n{'=' * 20} TRAILING DATA {'=' * 20}\n"
    trailing = b""
    marker_name = ""

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        idx = data.rfind(b"IEND")
        if idx != -1 and idx + 8 <= len(data):
            eof_pos = idx + 8
            trailing = data[eof_pos:]
            marker_name = f"PNG IEND (смещение {hex(eof_pos)})"

    elif data.startswith(b"\xff\xd8"):
        idx = data.rfind(b"\xff\xd9")
        if idx != -1:
            eof_pos = idx + 2
            trailing = data[eof_pos:]
            marker_name = f"JPEG EOI FF D9 (смещение {hex(eof_pos)})"

    elif data.startswith((b"GIF87a", b"GIF89a")):
        idx = data.rfind(b"\x3b")
        if idx != -1:
            eof_pos = idx + 1
            trailing = data[eof_pos:]
            marker_name = f"GIF trailer 0x3B (смещение {hex(eof_pos)})"

    if not marker_name:
        report.append(section_header + "[*] Сигнатура конца файла не проверялась для этого формата.")
        return

    if not trailing:
        report.append(section_header + f"[+] После {marker_name} лишних байтов нет.")
        return

    warn(f"Найдено {len(trailing)} байт после {marker_name}!")
    bin_path = out_dir / "trailing.bin"
    bin_path.write_bytes(trailing)
    ok(f"Хвост сохранён в: {bin_path}")

    printable = trailing.decode("utf-8", errors="replace")
    hex_preview = " ".join(f"{b:02x}" for b in trailing[:256])
    cpt_out = run_cpt_magic_on_blob(trailing, "trailing.bin", flag_regex)

    body = (
        f"[!] ОБНАРУЖЕНО {len(trailing)} байт после {marker_name}!\n"
        f"[+] Сохранено в файл: {bin_path.name}\n\n"
        f"{cpt_out}"
        f"--- Как текст ---\n{printable[:2000]}\n\n"
        f"--- Первые 256 байт (HEX) ---\n{hex_preview}"
    )
    report.append(section_header + body)


def extract_strings_py(data: bytes, min_len: int = 5) -> list[tuple[int, str]]:
    """Кроссплатформенный поиск ASCII и UTF-16 строк со смещениями."""
    patterns = [
        ("ascii", re.compile(rb"[\x20-\x7e]{%d,}" % min_len)),
        ("utf-16le", re.compile(rb"(?:[\x20-\x7e]\x00){%d,}" % min_len)),
        ("utf-16be", re.compile(rb"(?:\x00[\x20-\x7e]){%d,}" % min_len)),
    ]

    found: list[tuple[int, str]] = []
    for enc, regex in patterns:
        for m in regex.finditer(data):
            found.append((m.start(), m.group().decode(enc)))

    found.sort(key=lambda item: item[0])
    return found


def analyze_pdf_pure_py(data: bytes, out_dir: Path) -> str:
    """Распаковывает zlib/FlateDecode потоки PDF на чистом Python."""
    streams = re.findall(rb"stream[\r\n]+(.*?)[\r\n]+endstream", data, re.DOTALL)
    if not streams:
        return "[*] Потоки stream...endstream в PDF не найдены."

    pdf_dir = out_dir / "pdf_streams"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    extracted_texts: list[str] = []
    decompressed_count = 0

    for idx, raw_stream in enumerate(streams, 1):
        try:
            dec = zlib.decompress(raw_stream)
            decompressed_count += 1
            (pdf_dir / f"stream_{idx:03d}.bin").write_bytes(dec)
            # Вытаскиваем текстовые операторы PDF вида (Text) Tj / TJ
            text_chunks = re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*(?:Tj|'|\"|TJ)", dec)
            if text_chunks:
                joined = "".join(c.decode("utf-8", errors="replace") for c in text_chunks)
                if joined.strip():
                    extracted_texts.append(f"[Stream #{idx}]: {joined.strip()}")
        except Exception:
            pass

    res_lines = [f"[+] Распаковано FlateDecode-потоков: {decompressed_count} из {len(streams)} (в {pdf_dir})"]
    if extracted_texts:
        res_lines.append("--- ТЕКСТ ИЗ ПОТОКОВ PDF ---\n" + "\n".join(extracted_texts[:40]))
    return "\n".join(res_lines)


def analyze_document(filepath: Path, data: bytes, out_dir: Path, report: list[str]) -> None:
    """Гибридный анализ PDF и Office-документов."""
    ext = filepath.suffix.lower()
    section_header = f"\n{'=' * 20} DOCUMENT ANALYSIS ({ext.upper()}) {'=' * 20}\n"
    lines: list[str] = []

    if ext == ".pdf":
        info("Анализирую PDF (внешние утилиты + Pure-Python zlib)...")
        if shutil.which("pdftotext"):
            res = subprocess.run(["pdftotext", str(filepath), "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace")
            txt = clean_text(res.stdout)
            lines.append(f"--- PDFTOTEXT ---\n{txt[:3000] if txt else '[пусто]'}")
        if shutil.which("pdfimages"):
            pdf_img_dir = out_dir / "pdf_images"
            pdf_img_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(["pdfimages", "-all", str(filepath), str(pdf_img_dir / "img")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            imgs = list(pdf_img_dir.iterdir())
            if imgs:
                ok(f"Извлечено {len(imgs)} изображений из PDF в: {pdf_img_dir}")
                lines.append(f"--- PDFIMAGES ---\n[+] Извлечено {len(imgs)} файлов в {pdf_img_dir}")

        lines.append("--- PDF PURE-PYTHON ZLIB ---\n" + analyze_pdf_pure_py(data, out_dir))

    elif zipfile.is_zipfile(filepath):
        info(f"Распаковываю ZIP-структуру документа {filepath.name}...")
        doc_dir = out_dir / "doc_unpacked"
        doc_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(filepath, "r") as zf:
            zf.extractall(doc_dir)
            names = zf.namelist()
            lines.append(f"[+] Распаковано {len(names)} внутренних файлов в: {doc_dir}")
            lines.append("Список файлов:\n  " + "\n  ".join(names[:40]))

        xml_texts: list[str] = []
        for p in sorted(doc_dir.rglob("*")):
            if p.is_file() and p.suffix.lower() in {".xml", ".rels", ".txt"}:
                try:
                    raw_xml = p.read_text(encoding="utf-8", errors="ignore")
                    clean_xml = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw_xml)).strip()
                    if clean_xml:
                        xml_texts.append(f"[{p.relative_to(doc_dir)}]: {clean_xml[:500]}")
                except Exception:
                    pass
        if xml_texts:
            lines.append("\n--- ТЕКСТ ИЗ XML-СТРУКТУРЫ ---\n" + "\n".join(xml_texts[:25]))

    report.append(section_header + ("\n\n".join(lines) if lines else "[пусто]"))

# ==========================================
# АУДИО, GIF, STEGHIDE И APERI'SOLVE
# ==========================================

def extract_gif_frames(filepath: Path, data: bytes, out_dir: Path, report: list[str]) -> None:
    """Раскадровывает GIF через ffmpeg, а при его отсутствии — извлекает сырые кадры на чистом Python."""
    if filepath.suffix.lower() != ".gif" and not data.startswith((b"GIF87a", b"GIF89a")):
        return

    section_header = f"\n{'=' * 20} GIF FRAMES {'=' * 20}\n"
    frames_dir = out_dir / "gif_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    if shutil.which("ffmpeg"):
        info("Раскадровываю GIF через ffmpeg...")
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(filepath), str(frames_dir / "frame_%04d.png")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        count = len(list(frames_dir.glob("*.png")))
        if count > 0:
            ok(f"Извлечено {count} кадров GIF через ffmpeg в: {frames_dir}")
            report.append(section_header + f"[+] Извлечено {count} кадров (ffmpeg) в: {frames_dir}")
            return

    info("ffmpeg не найден — разделяю кадры GIF на чистом Python...")
    if len(data) < 13:
        return
    lsd_packed = data[10]
    pos = 13
    gct = b""
    if lsd_packed & 0x80:
        gct_size = 3 * (2 ** ((lsd_packed & 0x07) + 1))
        gct = data[pos:pos + gct_size]
        pos += gct_size

    header_prefix = data[:13] + gct
    gce_block = b""
    frame_idx = 0

    while pos < len(data):
        b = data[pos]
        if b == 0x3B:
            break
        elif b == 0x21:
            ext_label = data[pos + 1]
            end_ext = pos + 2
            while end_ext < len(data) and data[end_ext] != 0:
                end_ext += 1 + data[end_ext]
            end_ext += 1
            if ext_label == 0xF9:
                gce_block = data[pos:end_ext]
            pos = end_ext
        elif b == 0x2C:
            img_packed = data[pos + 9]
            end_img = pos + 10
            if img_packed & 0x80:
                lct_size = 3 * (2 ** ((img_packed & 0x07) + 1))
                end_img += lct_size
            end_img += 1
            while end_img < len(data) and data[end_img] != 0:
                end_img += 1 + data[end_img]
            end_img += 1
            frame_idx += 1
            single_gif = header_prefix + gce_block + data[pos:end_img] + b"\x3b"
            (frames_dir / f"frame_{frame_idx:04d}.gif").write_bytes(single_gif)
            gce_block = b""
            pos = end_img
        else:
            break

    if frame_idx > 0:
        ok(f"Извлечено {frame_idx} кадров GIF (Pure-Python) в: {frames_dir}")
        report.append(section_header + f"[+] Извлечено {frame_idx} кадров (Pure-Python) в: {frames_dir}")
    else:
        report.append(section_header + "[!] Не удалось разделить кадры GIF.")


def extract_wav_lsb(filepath: Path, out_dir: Path, flag_regex: str) -> str:
    """Извлекает младшие биты (LSB) из PCM WAV-файла на чистом Python."""
    if filepath.suffix.lower() != ".wav":
        return ""

    info("Проверяю младшие биты (LSB) в WAV-сэмплах...")
    try:
        with wave.open(str(filepath), "rb") as wf:
            sampwidth = wf.getsampwidth()
            frames = wf.readframes(min(wf.getnframes(), 500_000))
    except Exception as e:
        return f"--- WAV LSB ---\n[!] Не удалось прочитать WAV через стандартный модуль wave: {e}"

    if not frames or sampwidth not in (1, 2, 3, 4):
        return "--- WAV LSB ---\n[*] Нестандартная разрядность WAV, LSB пропущен."

    sample_bytes = frames[0::sampwidth]
    lsb_bits = [b & 1 for b in sample_bytes]

    lines = ["--- WAV LSB (Pure-Python) ---"]
    for order_name, bit_rev in [("MSB-first", False), ("LSB-first", True)]:
        out_bytes = bytearray()
        for i in range(0, len(lsb_bits) - 7, 8):
            byte_val = 0
            for bit_idx in range(8):
                bit = lsb_bits[i + bit_idx]
                shift = bit_idx if bit_rev else (7 - bit_idx)
                byte_val |= bit << shift
            out_bytes.append(byte_val)

        raw = bytes(out_bytes)
        lsb_file = out_dir / f"wav_lsb_{order_name.lower().replace('-', '_')}.bin"
        lsb_file.write_bytes(raw)

        found_strs = [s for _, s in extract_strings_py(raw, min_len=6)[:15]]
        cpt_out = run_cpt_magic_on_blob(raw[:4096], f"WAV LSB {order_name}", flag_regex)

        lines.append(f"[+] {order_name}: сохранено {len(raw)} байт -> {lsb_file.name}")
        if found_strs:
            lines.append("    Найденные строки: " + " | ".join(found_strs[:8]))
        if cpt_out:
            lines.append(cpt_out.strip())

    return "\n".join(lines)


def analyze_audio(filepath: Path, out_dir: Path, report: list[str], flag_regex: str, open_spec: bool = True) -> None:
    info("Выполняю аудио-анализ...")
    section_header = f"\n{'=' * 20} AUDIO ANALYSIS {'=' * 20}\n"
    lines: list[str] = []

    if shutil.which("ffprobe"):
        res = subprocess.run(
            ["ffprobe", "-hide_banner", str(filepath)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        )
        lines.append("--- FFPROBE ---\n" + clean_text(res.stdout))

    if shutil.which("sox"):
        spec_path = out_dir / f"{filepath.stem}_spectrogram.png"
        subprocess.run(
            ["sox", str(filepath), "-n", "spectrogram", "-o", str(spec_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if spec_path.is_file():
            ok(f"Спектрограмма сохранена: {spec_path}")
            lines.append(f"--- SOX SPECTROGRAM ---\n[+] Спектрограмма сохранена в: {spec_path}")
            if open_spec:
                webbrowser.open(spec_path.as_uri())
    else:
        lines.append("[*] Утилита 'sox' не установлена — генерация спектрограммы пропущена.")

    wav_lsb_report = extract_wav_lsb(filepath, out_dir, flag_regex)
    if wav_lsb_report:
        lines.append(wav_lsb_report)

    report.append(section_header + ("\n\n".join(lines) if lines else "[пусто]"))


def run_steghide_check(filepath: Path, out_dir: Path, password: str, report: list[str]) -> None:
    if filepath.suffix.lower() not in {".jpg", ".jpeg", ".bmp", ".wav", ".au"}:
        return
    if not shutil.which("steghide"):
        return

    info("Проверяю файл через steghide...")
    section_header = f"\n{'=' * 20} STEGHIDE {'=' * 20}\n"
    lines: list[str] = []

    res_info = subprocess.run(
        ["steghide", "info", "-p", password, str(filepath)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    lines.append(clean_text(res_info.stdout))

    extracted_dir = out_dir / "extracted_steghide"
    extracted_dir.mkdir(parents=True, exist_ok=True)
    res_ext = subprocess.run(
        ["steghide", "extract", "-sf", str(filepath), "-p", password, "-f"],
        cwd=str(extracted_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    ext_out = clean_text(res_ext.stdout)
    if res_ext.returncode == 0:
        ok(f"Steghide успешно извлёк данные в: {extracted_dir}")
        lines.append(f"[✔] Извлечено в {extracted_dir}:\n{ext_out}")
    else:
        lines.append(f"[*] Извлечение не удалось: {ext_out}")

    report.append(section_header + "\n".join(lines))


def upload_to_aperisolve(filepath: Path, password: str = "", deep: bool = False) -> str | None:
    base_url = "https://aperisolve.com"
    upload_url = f"{base_url}/upload"
    boundary = f"----WebKitFormBoundary{uuid.uuid4().hex}"
    mime_type = mimetypes.guess_type(filepath.name)[0] or "application/octet-stream"
    file_bytes = filepath.read_bytes()

    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"password\"\r\n\r\n{password}\r\n".encode("utf-8"),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"deep\"\r\n\r\n{'true' if deep else ''}\r\n".encode("utf-8"),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filepath.name}\"\r\nContent-Type: {mime_type}\r\n\r\n".encode("utf-8") + file_bytes + b"\r\n",
        f"--{boundary}--\r\n".encode("utf-8"),
    ]
    req = urllib.request.Request(
        upload_url,
        data=b"".join(parts),
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "StegoCLI/3.0",
            "Accept": "application/json, text/html",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            final_url = resp.geturl()
            raw_text = resp.read().decode("utf-8", errors="replace").strip()
            if raw_text.startswith("{"):
                data = json.loads(raw_text)
                result_path = data.get("url") or data.get("redirect") or data.get("hash")
                if result_path:
                    return result_path if result_path.startswith("http") else f"{base_url}/{result_path.lstrip('/')}"
            if final_url != upload_url:
                return final_url
    except Exception as e:
        warn(f"Не удалось загрузить файл на Aperi'Solve: {e}")
    return None
# ==========================================
# ТОЧКА ВХОДА CLI (MAIN)
# ==========================================

def main() -> None:
    parser = argparse.ArgumentParser(description="Гибридный стего-анализатор v3.0 (CLI + Pure-Python)")
    parser.add_argument("file", type=Path, nargs="?", help="Путь к исследуемому файлу")
    parser.add_argument(
        "--install-alias",
        nargs="?",
        const="stg",
        metavar="NAME",
        help="Прописать alias в ~/.zshrc или ~/.bashrc (по умолчанию: stg)",
    )
    parser.add_argument("--check-deps", action="store_true", help="Проверить установленные утилиты и алиас cpt")
    parser.add_argument("-o", "--out-dir", type=Path, help="Папка для артефактов (по умолчанию: <файл>_stg)")
    parser.add_argument("-m", "--min-len", type=int, default=5, help="Минимальная длина строк (по умолчанию: 5)")
    parser.add_argument("-g", "--grep", default=DEFAULT_FLAG_RE, help="Регулярка для поиска флагов")
    parser.add_argument("-e", "--extract", action="store_true", help="Извлечь вложения (binwalk -e или карвер)")
    parser.add_argument("-p", "--password", default="", help="Пароль для steghide и Aperi'Solve")
    parser.add_argument("--deep", action="store_true", help="Включить Deep analysis на Aperi'Solve")
    parser.add_argument("--no-web", action="store_true", help="Не открывать Aperi'Solve и спектрограмму в браузере")
    args = parser.parse_args()

    if args.check_deps:
        check_dependencies()
        if not args.file and not args.install_alias:
            return

    if args.install_alias:
        install_shell_alias(args.install_alias)
        if not args.file:
            return

    if not args.file:
        parser.error("укажите путь к файлу, --check-deps или --install-alias")

    filepath = args.file.resolve()
    if not filepath.is_file():
        err(f"Файл '{filepath}' не найден.")
        sys.exit(1)

    out_dir = args.out_dir.resolve() if args.out_dir else filepath.with_name(f"{filepath.stem}_stg")
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "report.txt"

    flag_pattern = re.compile(args.grep, re.IGNORECASE)
    found_flags: set[str] = set()
    sections: list[str] = []
    raw_bytes = filepath.read_bytes()

    # 1. File + Trailing Data
    mime_flag = "-I" if sys.platform == "darwin" else "--mime-type"
    f_desc = run_cmd_to_report(["file", str(filepath)], "FILE (описание)", sections, optional=True)
    f_mime = run_cmd_to_report(["file", mime_flag, "-b", str(filepath)], "FILE (MIME)", sections, optional=True)
    check_trailing_data(raw_bytes, out_dir, sections, args.grep)

    # 2. Метаданные: приоритет у exiftool, если не установлен — Pure-Python EXIF/XMP/COM
    if shutil.which("exiftool"):
        run_cmd_to_report(["exiftool", str(filepath)], "EXIFTOOL", sections)
    else:
        info("exiftool не найден — использую встроенный Pure-Python парсер метаданных...")
        py_meta = parse_jpeg_metadata(raw_bytes)
        if py_meta:
            sections.append(f"\n{'=' * 20} METADATA (Pure-Python EXIF/XMP/COM) {'=' * 20}\n" + "\n".join(py_meta))

    # 3. Полный список строк (ASCII + UTF-16)
    info("Извлекаю строки (ASCII + UTF-16)...")
    strings_list = extract_strings_py(raw_bytes, min_len=args.min_len)
    formatted_strings = "\n".join(f"[{hex(off)}] {s}" for off, s in strings_list) or "[пусто]"
    sections.append(f"\n{'=' * 20} STRINGS (всего: {len(strings_list)}) {'=' * 20}\n{formatted_strings}")

    # 4. Вложения: приоритет у binwalk, если не установлен — Pure-Python сигнатурный карвер
    if shutil.which("binwalk"):
        if args.extract:
            extracted_dir = out_dir / "extracted_binwalk"
            extracted_dir.mkdir(parents=True, exist_ok=True)
            bw_cmd = ["binwalk", "-e", "-C", str(extracted_dir), str(filepath)]
        else:
            bw_cmd = ["binwalk", str(filepath)]
        run_cmd_to_report(bw_cmd, "BINWALK", sections)
    else:
        scan_embedded_files_py(raw_bytes, out_dir, extract=args.extract, report=sections)

    file_info = f"{f_desc}\n{f_mime}".lower()
    ext = filepath.suffix.lower()
    is_image = ext in IMAGE_EXTS or "image/" in file_info
    is_audio = ext in AUDIO_EXTS or "audio/" in file_info
    is_doc = ext in DOC_EXTS or "application/pdf" in file_info

    # 5. Проверки для изображений
    if is_image:
        if ext == ".png" or "png" in file_info:
            inspect_png_chunks(raw_bytes, filepath, out_dir, sections)
            run_cmd_to_report(["pngcheck", "-v", str(filepath)], "PNGCHECK", sections, optional=True)

        if ext == ".gif" or "gif" in file_info:
            extract_gif_frames(filepath, raw_bytes, out_dir, sections)

        if (ext in {".png", ".bmp"} or "png" in file_info or "bitmap" in file_info) and shutil.which("zsteg"):
            info("Запускаю ZSTEG (только непустые результаты)...")
            res = subprocess.run(
                ["zsteg", "-a", str(filepath)],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                errors="replace",
            )
            z_lines = [line for line in clean_text(res.stdout).splitlines() if not line.rstrip().endswith("..")]
            sections.append(f"\n{'=' * 20} ZSTEG (найденные данные) {'=' * 20}\n" + ("\n".join(z_lines) or "[пусто]"))

        run_steghide_check(filepath, out_dir, args.password, sections)

        if not args.no_web:
            info("Загружаю изображение на Aperi'Solve...")
            result_url = upload_to_aperisolve(filepath, password=args.password, deep=args.deep)
            if result_url:
                ok(f"Aperi'Solve готов: {result_url}")
                sections.append(f"\n{'=' * 20} APERI'SOLVE {'=' * 20}\nURL: {result_url}")
                webbrowser.open(result_url)
            else:
                warn("Автозагрузка не удалась. Открываю главную страницу Aperi'Solve...")
                webbrowser.open("https://aperisolve.com")

    # 6. Проверки для аудио и документов
    if is_audio:
        analyze_audio(filepath, out_dir, sections, args.grep, open_spec=not args.no_web)
        run_steghide_check(filepath, out_dir, args.password, sections)

    if is_doc:
        analyze_document(filepath, raw_bytes, out_dir, sections)

    # 7. Финальный поиск флагов и сохранение отчёта
    full_body = "\n".join(sections)
    scan_for_flags(full_body, flag_pattern, found_flags)

    header = [f"ОТЧЁТ СТЕГО-АНАЛИЗА v3.0: {filepath.name}\nИсходный файл: {filepath}\nПапка артефактов: {out_dir}\n"]
    if found_flags:
        flags_block = "\n".join(f"  [🔥] {f}" for f in sorted(found_flags))
        header.append(f"{'=' * 20} НАЙДЕННЫЕ ФЛАГИ {'=' * 20}\n{flags_block}\n")

    report_path.write_text("\n".join(header) + full_body, encoding="utf-8")
    ok(f"Готово! Все артефакты и отчёт сохранены в: {out_dir}")


if __name__ == "__main__":
    main()
