#!/usr/bin/env python3
import argparse
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
import webbrowser
from pathlib import Path

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg", ".aiff", ".aif", ".m4a"}
ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


def clean_text(text: str) -> str:
    text = ANSI_ESCAPE_RE.sub("", text)
    lines = [line.split("\r")[-1] for line in text.splitlines()]
    return "\n".join(line for line in lines if line.strip()).strip()


def install_shell_alias(alias_name: str) -> None:
    """Автоматически добавляет alias в ~/.zshrc или ~/.bashrc."""
    script_path = Path(__file__).resolve()
    python_bin = Path(sys.executable).resolve()
    alias_line = f'alias {alias_name}="{python_bin} {script_path}"'

    shell = os.environ.get("SHELL", "")
    if "zsh" in shell or sys.platform == "darwin":
        rc_file = Path.home() / ".zshrc"
    else:
        rc_file = Path.home() / ".bashrc"

    existing = rc_file.read_text(encoding="utf-8") if rc_file.exists() else ""
    if f"alias {alias_name}=" in existing:
        print(f"[*] Алиас '{alias_name}' уже прописан в {rc_file}.")
        print(f"    Если нужно обновить путь, отредактируйте строку в {rc_file} вручную.")
        return

    with rc_file.open("a", encoding="utf-8") as f:
        f.write(f"\n# Stego CLI alias\n{alias_line}\n")

    print(f"[✔] Алиас добавлен в {rc_file}:")
    print(f"    {alias_line}")
    print(f"\n[*] Чтобы применить его прямо сейчас, выполните:\n    source {rc_file}")


def run_cmd_to_report(cmd: list[str], title: str, report: list[str]) -> str:
    print(f"[*] Выполняю {title}...")
    section_header = f"\n{'=' * 20} {title} {'=' * 20}\n"

    if not shutil.which(cmd[0]):
        msg = f"[!] Утилита '{cmd[0]}' не найдена в PATH — шаг пропущен."
        report.append(section_header + msg)
        return msg

    res = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    output = clean_text(res.stdout) or "[пусто]"
    report.append(section_header + output)
    return output


def extract_strings_py(data: bytes, min_len: int = 4) -> list[tuple[int, str]]:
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


def check_trailing_data(data: bytes, report: list[str]) -> None:
    """Проверяет скрытые данные после стандартного конца файла (IEND, FF D9 и т.д.)."""
    print("[*] Проверяю данные после конца файла (Trailing Data)...")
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

    print(f"[!] ВНИМАНИЕ: найдено {len(trailing)} байт после {marker_name}!")
    printable = trailing.decode("utf-8", errors="replace")
    hex_preview = " ".join(f"{b:02x}" for b in trailing[:256])
    body = (
        f"[!] ОБНАРУЖЕНО {len(trailing)} байт после {marker_name}!\n\n"
        f"--- Как текст ---\n{printable}\n\n"
        f"--- Первые 256 байт (HEX) ---\n{hex_preview}"
    )
    report.append(section_header + body)


def analyze_audio(filepath: Path, report: list[str], open_spec: bool = True) -> None:
    """Анализ аудио: информация о потоках (ffprobe/soxi) и генерация спектрограммы (sox)."""
    print("[*] Выполняю аудио-анализ (спектрограмма и потоки)...")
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
        spec_path = filepath.with_name(f"{filepath.stem}_spectrogram.png")
        subprocess.run(
            ["sox", str(filepath), "-n", "spectrogram", "-o", str(spec_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if spec_path.is_file():
            print(f"[+] Спектрограмма сохранена: {spec_path}")
            lines.append(f"--- SOX SPECTROGRAM ---\n[+] Спектрограмма сохранена в: {spec_path}")
            if open_spec:
                webbrowser.open(spec_path.as_uri())
        else:
            lines.append("--- SOX SPECTROGRAM ---\n[!] Не удалось построить спектрограмму (возможно, формат не поддерживается sox).")
    else:
        lines.append("[!] Утилита 'sox' не найдена в PATH (для спектрограмм установите: brew install sox / apt install sox).")

    report.append(section_header + ("\n\n".join(lines) if lines else "[пусто]"))


def upload_to_aperisolve(filepath: Path, password: str = "", deep: bool = False) -> str | None:
    """Загружает файл на Aperi'Solve и возвращает URL страницы с анализом."""
    base_url = "https://aperisolve.com"
    upload_url = f"{base_url}/upload"
    boundary = f"----WebKitFormBoundary{uuid.uuid4().hex}"

    mime_type = mimetypes.guess_type(filepath.name)[0] or "application/octet-stream"
    file_bytes = filepath.read_bytes()

    parts = [
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="password"\r\n\r\n{password}\r\n'.encode("utf-8"),
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="deep"\r\n\r\n{"true" if deep else ""}\r\n'.encode("utf-8"),
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filepath.name}"\r\n'
        f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8") + file_bytes + b"\r\n",
        f"--{boundary}--\r\n".encode("utf-8"),
    ]
    body = b"".join(parts)

    req = urllib.request.Request(
        upload_url,
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "StegoCLI/1.0",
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

    except urllib.error.HTTPError as e:
        print(f"[!] Ошибка Aperi'Solve HTTP {e.code}: {e.reason}")
    except Exception as e:
        print(f"[!] Не удалось загрузить файл на Aperi'Solve: {e}")

    return None


def main():
    parser = argparse.ArgumentParser(description="Автоматический стего-анализатор (macOS / Linux)")
    parser.add_argument("file", type=Path, nargs="?", help="Путь к исследуемому файлу")
    parser.add_argument(
        "--install-alias",
        nargs="?",
        const="stg",
        metavar="NAME",
        help="Автоматически прописать alias в ~/.zshrc или ~/.bashrc (по умолчанию: stg)",
    )
    parser.add_argument("-o", "--output", type=Path, help="Путь для сохранения отчёта (по умолчанию: <файл>_report.txt)")
    parser.add_argument("-m", "--min-len", type=int, default=5, help="Минимальная длина строк (по умолчанию: 5)")
    parser.add_argument("-g", "--grep", type=str, help="Регулярка для фильтрации строк (например, 'flag\\{.*\\}')")
    parser.add_argument("-e", "--extract", action="store_true", help="Извлечь вложения через binwalk -e")
    parser.add_argument("-p", "--password", default="", help="Пароль для Aperi'Solve")
    parser.add_argument("--deep", action="store_true", help="Включить Deep analysis на Aperi'Solve")
    parser.add_argument("--no-web", action="store_true", help="Не открывать Aperi'Solve и спектрограмму в браузере")
    args = parser.parse_args()

    # Режим установки алиаса
    if args.install_alias:
        install_shell_alias(args.install_alias)
        if not args.file:
            return

    if not args.file:
        parser.error("укажите путь к файлу для анализа или используйте --install-alias")

    filepath = args.file.resolve()
    if not filepath.is_file():
        print(f"Ошибка: файл '{filepath}' не найден.", file=sys.stderr)
        sys.exit(1)
    
    report_path = args.output.resolve() if args.output else filepath.with_name(f"{filepath.stem}_report.txt")
    report: list[str] = [f"ОТЧЁТ СТЕГО-АНАЛИЗА: {filepath.name}\nПуть: {filepath}\n"]
    raw_bytes = filepath.read_bytes()

    # 1. File + Trailing Data + Exiftool
    mime_flag = "-I" if sys.platform == "darwin" else "--mime-type"
    f_desc = run_cmd_to_report(["file", str(filepath)], "FILE (описание)", report)
    f_mime = run_cmd_to_report(["file", mime_flag, "-b", str(filepath)], "FILE (MIME)", report)
    check_trailing_data(raw_bytes, report)
    run_cmd_to_report(["exiftool", str(filepath)], "EXIFTOOL", report)

    # 2. Полный список строк (ASCII + UTF-16)
    print("[*] Извлекаю строки (ASCII + UTF-16)...")
    strings_list = extract_strings_py(raw_bytes, min_len=args.min_len)
    if args.grep:
        pattern = re.compile(args.grep, re.IGNORECASE)
        strings_list = [(off, s) for off, s in strings_list if pattern.search(s)]
    
    formatted_strings = "\n".join(f"[{hex(off)}] {s}" for off, s in strings_list) or "[пусто]"
    report.append(f"\n{'=' * 20} STRINGS (всего: {len(strings_list)}) {'=' * 20}\n{formatted_strings}")

    # 3. Binwalk
    bw_cmd = ["binwalk", "-e", str(filepath)] if args.extract else ["binwalk", str(filepath)]
    run_cmd_to_report(bw_cmd, "BINWALK", report)

    file_info = f"{f_desc}\n{f_mime}".lower()
    is_image = filepath.suffix.lower() in IMAGE_EXTS or "image/" in file_info
    is_audio = filepath.suffix.lower() in AUDIO_EXTS or "audio/" in file_info

    # 4. Проверки для изображений (отфильтрованный Zsteg + Aperi'Solve)
    if is_image:
        if filepath.suffix.lower() in {".png", ".bmp"} or "png" in file_info or "bitmap" in file_info:
            print("[*] Запускаю ZSTEG (только непустые результаты)...")
            section_header = f"\n{'=' * 20} ZSTEG (найденные данные) {'=' * 20}\n"
            if shutil.which("zsteg"):
                res = subprocess.run(
                    ["zsteg", "-a", str(filepath)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    errors="replace",
                )
                z_lines = [
                    line for line in clean_text(res.stdout).splitlines()
                    if not line.rstrip().endswith("..")
                ]
                z_out = "\n".join(z_lines) or "[пусто]"
                report.append(section_header + z_out)
            else:
                report.append(section_header + "[!] Утилита 'zsteg' не найдена в PATH.")

        if not args.no_web:
            print("[*] Загружаю изображение на Aperi'Solve...")
            result_url = upload_to_aperisolve(filepath, password=args.password, deep=args.deep)
            if result_url:
                print(f"[+] Aperi'Solve готов: {result_url}")
                report.append(f"\n{'=' * 20} APERI'SOLVE {'=' * 20}\nURL: {result_url}")
                webbrowser.open(result_url)
            else:
                print("[!] Автозагрузка не удалась. Открываю главную страницу Aperi'Solve...")
                webbrowser.open("https://aperisolve.com")

    # 5. Проверки для аудиофайлов (спектрограмма + ffprobe)
    if is_audio:
        analyze_audio(filepath, report, open_spec=not args.no_web)

    # Записываем весь отчёт в файл
    report_path.write_text("\n".join(report), encoding="utf-8")
    print(f"\n[✔] Готово! Полный отчёт сохранён в: {report_path}")

if __name__ == "__main__":
    main()
