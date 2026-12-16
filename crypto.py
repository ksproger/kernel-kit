#!/usr/bin/env python3
import argparse
import base64
import gzip
import hashlib
import math
import os
import re
import string
import sys
import urllib.parse
import zlib
from collections import Counter, deque
from pathlib import Path
from typing import Callable

DEFAULT_FLAG_RE = r"(?:flag|ctf|cyberquest)\{[a-zA-Z0-9_\-!@#$%^&*()+=\[\]:;\"'<>,.?/\\|~`]+\}"
B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

EN_FREQ = {
    " ": 0.15, "e": 0.127, "t": 0.091, "a": 0.082, "o": 0.075,
    "i": 0.070, "n": 0.067, "s": 0.063, "h": 0.061, "r": 0.060,
    "d": 0.043, "l": 0.040, "u": 0.028, "c": 0.028, "m": 0.024,
}

# ==========================================
# 1. СИСТЕМНЫЕ УТИЛИТЫ И ВВОД/ВЫВОД
# ==========================================

def install_shell_alias(alias_name: str = "cpt") -> None:
    script_path = Path(__file__).resolve()
    python_bin = Path(sys.executable).resolve()
    alias_line = f'alias {alias_name}="{python_bin} {script_path}"'

    shell = os.environ.get("SHELL", "")
    rc_file = Path.home() / (".zshrc" if ("zsh" in shell or sys.platform == "darwin") else ".bashrc")

    existing = rc_file.read_text(encoding="utf-8") if rc_file.exists() else ""
    if f"alias {alias_name}=" in existing:
        print(f"[*] Алиас '{alias_name}' уже прописан в {rc_file}.")
        return

    with rc_file.open("a", encoding="utf-8") as f:
        f.write(f"\n# Crypto CLI alias\n{alias_line}\n")

    print(f"[✔] Алиас добавлен в {rc_file}:\n    {alias_line}")
    print(f"\n[*] Примените сейчас: source {rc_file}")


def load_input_bytes(raw_arg: str | None, file_path: Path | None) -> bytes:
    if file_path:
        p = file_path.resolve()
        if not p.is_file():
            print(f"[!] Ошибка: файл '{p}' не найден.", file=sys.stderr)
            sys.exit(1)
        return p.read_bytes()

    if raw_arg is not None:
        return raw_arg.encode("utf-8")

    if not sys.stdin.isatty():
        return sys.stdin.buffer.read().strip()

    print("[!] Ошибка: укажите строку, файл (-f) или передайте данные через pipe.", file=sys.stderr)
    sys.exit(1)


def bytes_preview(data: bytes, limit: int = 300) -> str:
    try:
        text = data.decode("utf-8")
        if sum(1 for c in text if c in string.printable) / max(len(text), 1) > 0.85:
            return text if len(text) <= limit else text[:limit] + f"... [+{len(text) - limit} симв.]"
    except UnicodeDecodeError:
        pass
    hex_str = data.hex()
    return f"<HEX: {hex_str[:limit]}{'...' if len(hex_str) > limit else ''}>"


# ==========================================
# 2. SCORING & FLAG ENGINE
# ==========================================

def score_bytes(data: bytes) -> float:
    if not data:
        return -999.0

    printable_set = set(string.printable.encode("ascii"))
    ratio = sum(1 for b in data if b in printable_set) / len(data)
    if ratio < 0.80:
        return -100.0 + ratio * 50

    score = ratio * 30.0
    lower_data = data.lower()
    for ch, weight in EN_FREQ.items():
        score += lower_data.count(ch.encode("ascii")) * weight * 10.0

    if b"{" in data and b"}" in data:
        score += 25.0

    return score / max(len(data) ** 0.35, 1.0)


def check_flag(data: bytes, pattern: re.Pattern[bytes]) -> str | None:
    m = pattern.search(data)
    return m.group(0).decode("utf-8", errors="replace") if m else None


# ==========================================
# 3. БАЗОВЫЕ ОПЕРАЦИИ И ДЕКОДЕРЫ
# ==========================================

def op_from_hex(data: bytes) -> bytes:
    cleaned = re.sub(rb"[\s:\\x0x,-]", b"", data.strip())
    if len(cleaned) % 2 != 0 or not re.fullmatch(rb"[0-9a-fA-F]+", cleaned):
        raise ValueError("Not valid hex")
    return bytes.fromhex(cleaned.decode("ascii"))


def op_to_hex(data: bytes) -> bytes:
    return data.hex().encode("ascii")


def op_from_b64(data: bytes) -> bytes:
    cleaned = b"".join(data.split())
    if len(cleaned) < 4 or not re.fullmatch(rb"[A-Za-z0-9+/=_-]+", cleaned):
        raise ValueError("Not valid base64")
    cleaned += b"=" * ((-len(cleaned)) % 4)
    cleaned = cleaned.replace(b"-", b"+").replace(b"_", b"/")
    res = base64.b64decode(cleaned, validate=True)
    if res == data:
        raise ValueError("No change")
    return res


def op_to_b64(data: bytes) -> bytes:
    return base64.b64encode(data)


def op_from_b32(data: bytes) -> bytes:
    cleaned = b"".join(data.split()).upper()
    if len(cleaned) < 8 or not re.fullmatch(rb"[A-Z2-7=]+", cleaned):
        raise ValueError("Not valid base32")
    cleaned += b"=" * ((-len(cleaned)) % 8)
    return base64.b32decode(cleaned)


def op_from_b58(data: bytes) -> bytes:
    s = data.strip().decode("ascii")
    if len(s) < 4 or any(c not in B58_ALPHABET for c in s):
        raise ValueError("Not Base58")
    num = 0
    for char in s:
        num = num * 58 + B58_ALPHABET.index(char)
    res = num.to_bytes((num.bit_length() + 7) // 8, "big") if num > 0 else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\x00" * pad + res


def op_from_b85(data: bytes) -> bytes:
    cleaned = data.strip()
    if len(cleaned) < 4:
        raise ValueError("Too short for base85")
    return base64.b85decode(cleaned)


def op_from_bin(data: bytes) -> bytes:
    cleaned = re.sub(rb"[\s,;|]", b"", data.strip())
    if len(cleaned) < 8 or not re.fullmatch(rb"[01]+", cleaned):
        raise ValueError("Not binary")
    step = 8 if len(cleaned) % 8 == 0 else (7 if len(cleaned) % 7 == 0 else 0)
    if not step:
        raise ValueError("Invalid bit length")
    return bytes(int(cleaned[i:i + step], 2) for i in range(0, len(cleaned), step))


def op_from_dec(data: bytes) -> bytes:
    parts = re.findall(rb"\d+", data)
    if len(parts) < 3:
        raise ValueError("Not decimal bytes")
    vals = [int(p) for p in parts]
    if not all(0 <= v <= 255 for v in vals):
        raise ValueError("Out of byte range")
    if len(b"".join(parts)) / max(len(data.strip()), 1) < 0.5:
        raise ValueError("Too much non-numeric text")
    return bytes(vals)


def op_url_decode(data: bytes) -> bytes:
    if b"%" not in data and b"+" not in data:
        raise ValueError("No URL encoding")
    res = urllib.parse.unquote_to_bytes(data)
    if res == data:
        raise ValueError("No change")
    return res


def op_from_punycode(data: bytes) -> bytes:
    text = data.strip().decode("ascii")
    if "xn--" not in text.lower():
        raise ValueError("No punycode prefix")
    return text.encode("ascii").decode("idna").encode("utf-8")


def op_from_tap_code(data: bytes) -> bytes:
    text = data.strip().decode("ascii")
    pairs = re.findall(r"\b([1-5])([1-5])\b", text)
    if len(pairs) < 3 or len(pairs) * 2 / max(len(re.sub(r"\s+", "", text)), 1) < 0.8:
        raise ValueError("Not Tap Code")
    grid = [
        ["A", "B", "C", "D", "E"],
        ["F", "G", "H", "I", "J"],
        ["L", "M", "N", "O", "P"],
        ["Q", "R", "S", "T", "U"],
        ["V", "W", "X", "Y", "Z"],
    ]
    return "".join(grid[int(r) - 1][int(c) - 1] for r, c in pairs).encode("ascii")


def op_rot(data: bytes, shift: int = 13) -> bytes:
    out = bytearray()
    for b in data:
        if 65 <= b <= 90:
            out.append((b - 65 + shift) % 26 + 65)
        elif 97 <= b <= 122:
            out.append((b - 97 + shift) % 26 + 97)
        else:
            out.append(b)
    return bytes(out)


def op_rot47(data: bytes) -> bytes:
    return bytes(33 + ((b - 33 + 47) % 94) if 33 <= b <= 126 else b for b in data)


def op_atbash(data: bytes) -> bytes:
    out = bytearray()
    for b in data:
        if 65 <= b <= 90:
            out.append(90 - (b - 65))
        elif 97 <= b <= 122:
            out.append(122 - (b - 97))
        else:
            out.append(b)
    return bytes(out)


def op_rev(data: bytes) -> bytes:
    if len(data) < 2:
        raise ValueError("Too short")
    return data[::-1]


def op_decompress(data: bytes) -> bytes:
    return gzip.decompress(data) if data.startswith(b"\x1f\x8b") else zlib.decompress(data)


def op_xor_bytes(data: bytes, key: bytes) -> bytes:
    if not key:
        raise ValueError("Empty XOR key")
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def op_vigenere_decrypt(data: bytes, key: str) -> bytes:
    clean_key = [ord(c.upper()) - 65 for c in key if "A" <= c.upper() <= "Z"]
    if not clean_key:
        raise ValueError("Invalid Vigenere key")
    out = bytearray()
    k_idx = 0
    for b in data:
        if 65 <= b <= 90:
            out.append((b - 65 - clean_key[k_idx % len(clean_key)]) % 26 + 65)
            k_idx += 1
        elif 97 <= b <= 122:
            out.append((b - 97 - clean_key[k_idx % len(clean_key)]) % 26 + 97)
            k_idx += 1
        else:
            out.append(b)
    return bytes(out)


def op_rc4(data: bytes, key: bytes) -> bytes:
    S = list(range(256))
    j = 0
    for i in range(256):
        j = (j + S[i] + key[i % len(key)]) % 256
        S[i], S[j] = S[j], S[i]
    i = j = 0
    out = bytearray()
    for byte in data:
        i = (i + 1) % 256
        j = (j + S[i]) % 256
        S[i], S[j] = S[j], S[i]
        out.append(byte ^ S[(S[i] + S[j]) % 256])
    return bytes(out)


MAGIC_OPS: list[tuple[str, Callable[[bytes], bytes]]] = [
    ("from_hex", op_from_hex),
    ("from_b64", op_from_b64),
    ("from_b32", op_from_b32),
    ("from_b58", op_from_b58),
    ("from_b85", op_from_b85),
    ("from_bin", op_from_bin),
    ("from_dec", op_from_dec),
    ("url_decode", op_url_decode),
    ("punycode", op_from_punycode),
    ("tap_code", op_from_tap_code),
    ("rot13", lambda d: op_rot(d, 13)),
    ("rot47", op_rot47),
    ("atbash", op_atbash),
    ("decompress", op_decompress),
    ("reverse", op_rev),
]
# ==========================================
# 4. РЕЖИМ MANUAL (КОНВЕЙЕР / RECIPE)
# ==========================================

def parse_key_bytes(raw_key: str) -> bytes:
    """Парсит ключ: hex вида 0x42 или обычную строку."""
    if raw_key.startswith(("0x", "0X")):
        hex_part = raw_key[2:]
        if len(hex_part) % 2 != 0:
            hex_part = "0" + hex_part
        return bytes.fromhex(hex_part)
    return raw_key.encode("utf-8")


def apply_manual_step(data: bytes, step_str: str) -> bytes:
    """Применяет одну операцию из ручного рецепта."""
    step = step_str.strip()
    name, param = step.split(":", 1) if ":" in step else (step, "")
    name = name.lower().strip()
    param = param.strip()

    if name == "from_hex":
        return op_from_hex(data)
    if name == "to_hex":
        return op_to_hex(data)
    if name in ("from_b64", "b64d"):
        return op_from_b64(data)
    if name in ("to_b64", "b64e"):
        return op_to_b64(data)
    if name in ("from_b32", "b32d"):
        return op_from_b32(data)
    if name in ("from_b58", "b58d"):
        return op_from_b58(data)
    if name in ("from_b85", "b85d"):
        return op_from_b85(data)
    if name in ("from_bin", "bin"):
        return op_from_bin(data)
    if name in ("from_dec", "dec"):
        return op_from_dec(data)
    if name in ("url", "url_decode"):
        return op_url_decode(data)
    if name in ("puny", "punycode"):
        return op_from_punycode(data)
    if name in ("tap", "tap_code"):
        return op_from_tap_code(data)
    if name == "rot":
        return op_rot(data, int(param) if param else 13)
    if name == "rot47":
        return op_rot47(data)
    if name == "atbash":
        return op_atbash(data)
    if name in ("rev", "reverse"):
        return op_rev(data)
    if name in ("unzip", "decompress"):
        return op_decompress(data)
    if name == "xor":
        if not param:
            raise ValueError("Укажите ключ для xor, например xor:0x42 или xor:secret")
        return op_xor_bytes(data, parse_key_bytes(param))
    if name in ("vig", "vigenere"):
        if not param:
            raise ValueError("Укажите ключ для Виженера, например vig:secret")
        return op_vigenere_decrypt(data, param)
    if name == "rc4":
        if not param:
            raise ValueError("Укажите ключ для RC4, например rc4:secret или rc4:0xdeadbeef")
        return op_rc4(data, parse_key_bytes(param))
    if name == "slice":
        parts = param.split(":")
        start = int(parts[0]) if parts[0] else None
        end = int(parts[1]) if len(parts) > 1 and parts[1] else None
        return data[start:end]

    raise ValueError(f"Неизвестная операция в рецепте: '{name}'")


def mode_manual(data: bytes, recipe: str, output_file: Path | None = None) -> None:
    """Выполняет последовательность операций пользователя над данными."""
    steps = [s.strip() for s in re.split(r"->|,", recipe) if s.strip()]
    if not steps:
        print("[!] Пустой рецепт. Пример: -r 'from_hex -> xor:0x5a -> vig:key -> from_b64'")
        return

    current = data
    print(f"[*] Запускаю конвейер из {len(steps)} шаг(ов)...")
    for idx, step in enumerate(steps, 1):
        try:
            current = apply_manual_step(current, step)
            print(f"  [{idx}] {step} -> {bytes_preview(current, 120)}")
        except Exception as e:
            print(f"[!] Ошибка на шаге {idx} ('{step}'): {e}", file=sys.stderr)
            sys.exit(1)

    print("\n" + "=" * 20 + " ИТОГОВЫЙ РЕЗУЛЬТАТ " + "=" * 20)
    try:
        print(current.decode("utf-8"))
    except UnicodeDecodeError:
        print(f"[Бинарные данные, {len(current)} байт]")
        print("HEX:", current.hex())

    if output_file:
        output_file.write_bytes(current)
        print(f"\n[✔] Результат сохранён в: {output_file}")


# ==========================================
# 5. РЕЖИМ MAGIC (РЕКУРСИВНЫЙ BFS-ОБХОД)
# ==========================================

def mode_magic(
    data: bytes,
    max_depth: int = 4,
    flag_regex: str = DEFAULT_FLAG_RE,
    top_n: int = 5,
    output_file: Path | None = None,
) -> None:
    """Рекурсивно перебирает комбинации декодировок (BFS) до нахождения флага."""
    pattern = re.compile(flag_regex.encode("utf-8"), re.IGNORECASE)
    print(f"[*] Запускаю Magic-обход (макс. глубина: {max_depth})...")

    initial_flag = check_flag(data, pattern)
    if initial_flag:
        print(f"[✔] Флаг найден сразу во входных данных: {initial_flag}")
        return

    queue: deque[tuple[bytes, list[str]]] = deque([(data, [])])
    visited: set[bytes] = {hashlib.sha256(data).digest()}

    candidates: list[tuple[float, list[str], bytes]] = []
    found_flags: list[tuple[str, list[str], bytes]] = []

    while queue:
        curr_bytes, path = queue.popleft()
        if len(path) >= max_depth:
            continue

        for op_name, op_func in MAGIC_OPS:
            if path and path[-1] == op_name and op_name in ("reverse", "rot13", "rot47", "atbash"):
                continue

            try:
                nxt = op_func(curr_bytes)
            except Exception:
                continue

            if not nxt or nxt == curr_bytes or len(nxt) > 5_000_000:
                continue

            digest = hashlib.sha256(nxt).digest()
            if digest in visited:
                continue
            visited.add(digest)

            new_path = path + [op_name]
            flag_hit = check_flag(nxt, pattern)
            if flag_hit:
                found_flags.append((flag_hit, new_path, nxt))
                continue

            sc = score_bytes(nxt)
            if sc > 0:
                candidates.append((sc, new_path, nxt))

            if sc > -20 or op_name == "decompress":
                queue.append((nxt, new_path))

    if found_flags:
        print(f"\n[✔] НАЙДЕНО СОВПАДЕНИЕ С ФЛАГОМ ({len(found_flags)}):")
        for flag_str, path, full_bytes in found_flags:
            print(f"  Путь: {' -> '.join(path)}")
            print(f"  Флаг: {flag_str}")
            print(f"  Контекст: {bytes_preview(full_bytes, 250)}\n")
        if output_file:
            output_file.write_bytes(found_flags[0][2])
            print(f"[✔] Полный вывод лучшего совпадения сохранён в: {output_file}")
        return

    candidates.sort(key=lambda x: x[0], reverse=True)
    if not candidates:
        print("[!] Magic не нашёл осмысленных декодировок. Попробуйте 'analise', 'xor' или 'full'.")
        return

    print(f"\n[*] Флаг по маске не найден. Топ-{min(top_n, len(candidates))} лучших веток:")
    for rank, (sc, path, res_bytes) in enumerate(candidates[:top_n], 1):
        print(f"\n--- #{rank} (Score: {sc:.2f}) | Путь: {' -> '.join(path)} ---")
        print(bytes_preview(res_bytes, 300))

    if output_file and candidates:
        output_file.write_bytes(candidates[0][2])
        print(f"\n[✔] Лучший результат (#1) сохранён в: {output_file}")
# ==========================================
# 6. РЕЖИМ ANALISE (ЭВРИСТИКА И СТРУКТУРА)
# ==========================================

MORSE_MAP = {
    ".-": "A", "-...": "B", "-.-.": "C", "-..": "D", ".": "E",
    "..-.": "F", "--.": "G", "....": "H", "..": "I", ".---": "J",
    "-.-": "K", ".-..": "L", "--": "M", "-.": "N", "---": "O",
    ".--.": "P", "--.-": "Q", ".-.": "R", "...": "S", "-": "T",
    "..-": "U", "...-": "V", ".--": "W", "-..-": "X", "-.--": "Y",
    "--..": "Z", "-----": "0", ".----": "1", "..---": "2", "...--": "3",
    "....-": "4", ".....": "5", "-....": "6", "--...": "7", "---..": "8",
    "----.": "9", "..--.-": "_", ".-.-.-": ".", "--..--": ",", "..--..": "?",
}


def decode_morse_tokens(tokens: list[str], dot: str, dash: str, sep: str) -> str:
    """Переводит последовательность из 3 токенов (точка, тире, разделитель) в текст."""
    letters: list[str] = []
    curr_code: list[str] = []
    for t in tokens:
        if t == dot:
            curr_code.append(".")
        elif t == dash:
            curr_code.append("-")
        elif t == sep:
            if curr_code:
                letters.append(MORSE_MAP.get("".join(curr_code), "?"))
                curr_code.clear()
    if curr_code:
        letters.append(MORSE_MAP.get("".join(curr_code), "?"))
    return "".join(letters)


def calc_entropy(data: bytes) -> float:
    """Вычисляет энтропию Шеннона (от 0 до 8 бит/байт)."""
    if not data:
        return 0.0
    counts = Counter(data)
    length = len(data)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def calc_ioc(text: str) -> float:
    """Вычисляет Индекс Совпадений (Index of Coincidence) для букв A-Z."""
    letters = [c.upper() for c in text if "A" <= c.upper() <= "Z"]
    n = len(letters)
    if n < 2:
        return 0.0
    counts = Counter(letters)
    return sum(c * (c - 1) for c in counts.values()) / (n * (n - 1))


def try_binary_mapping(tokens: list[str], t0: str, t1: str) -> list[tuple[str, bytes]]:
    """Превращает последовательность двух токенов в байты (8-бит и 7-бит)."""
    bits = "".join("0" if t == t0 else "1" for t in tokens)
    results: list[tuple[str, bytes]] = []

    for step in (8, 7):
        usable_len = (len(bits) // step) * step
        if usable_len < step:
            continue
        trimmed = bits[:usable_len]
        raw = bytes(int(trimmed[i:i + step], 2) for i in range(0, usable_len, step))
        results.append((f"{step}-bit ({t0}=0, {t1}=1)", raw))
    return results


def mode_analise(data: bytes) -> None:
    """Проводит структурный, статистический и стеганографический анализ текста."""
    print("=" * 20 + " ЭВРИСТИЧЕСКИЙ АНАЛИЗ (ANALISE) " + "=" * 20)
    entropy = calc_entropy(data)
    print(f"[*] Размер данных: {len(data)} байт | Энтропия Шеннона: {entropy:.3f} / 8.000")

    if entropy > 7.5:
        print("  -> [!] Высокая энтропия: похоже на сжатый архив, случайный шум или AES/XOR.")

    try:
        text = data.decode("utf-8").strip()
    except UnicodeDecodeError:
        print("[!] Данные не являются UTF-8 текстом. Проверьте через 'cpt xor' или 'binwalk'.")
        return

    lines = [ln for ln in text.splitlines() if ln.strip()]
    words = text.split()
    unique_chars = set(text)
    unique_words = list(dict.fromkeys(words))
    ioc = calc_ioc(text)

    print(f"[*] Строк: {len(lines)} | Слов: {len(words)} (уникальных: {len(unique_words)}) | Уникальных символов: {len(unique_chars)}")
    if ioc > 0:
        hint = "открытый текст / Цезарь / простая замена (~0.066)" if ioc > 0.055 else "полиалфавитный шифр / Виженер / XOR (~0.038)"
        print(f"[*] Индекс совпадений (IoC): {ioc:.4f} ({hint})")

    # 1. Классическая азбука Морзе (.- / и пробелы)
    if set(text) <= {".", "-", "/", " ", "\n", "\t"} and len(words) >= 3:
        morse_out = "".join(MORSE_MAP.get(w, " " if w == "/" else "?") for w in words)
        print(f"\n[✔] Обнаружена классическая азбука Морзе:\n    -> {morse_out}")

    # 2. Бинарный стего-текст (ровно 2 уникальных слова)
    if len(unique_words) == 2 and len(words) >= 7:
        w0, w1 = unique_words[0], unique_words[1]
        print(f"\n[!] ПАТТЕРН: ровно 2 уникальных слова ('{w0}' и '{w1}'). Пробую бинарное декодирование...")
        for label, decoded in try_binary_mapping(words, w0, w1) + try_binary_mapping(words, w1, w0):
            if score_bytes(decoded) > 0:
                print(f"  [✔] {label}: {bytes_preview(decoded, 250)}")

    # 3. Стего по 2 уникальным символам (пробел/таб, спецсимволы и т.д.)
    non_nl = [c for c in text if c not in ("\n", "\r")]
    uniq_nn = list(dict.fromkeys(non_nl))
    if len(uniq_nn) == 2 and len(non_nl) >= 7:
        c0, c1 = uniq_nn[0], uniq_nn[1]
        print(f"\n[!] ПАТТЕРН: ровно 2 уникальных символа ({repr(c0)} и {repr(c1)}). Пробую бинарное декодирование...")
        for label, decoded in try_binary_mapping(non_nl, c0, c1) + try_binary_mapping(non_nl, c1, c0):
            if score_bytes(decoded) > 0:
                print(f"  [✔] {label}: {bytes_preview(decoded, 250)}")

    # 4. Стего-Морзе на 3 уникальных словах
    if len(unique_words) == 3 and len(words) >= 6:
        w0, w1, w2 = unique_words
        print(f"\n[!] ПАТТЕРН: ровно 3 уникальных слова ({unique_words}). Пробую перебор Морзе...")
        perms = [(w0, w1, w2), (w0, w2, w1), (w1, w0, w2), (w1, w2, w0), (w2, w0, w1), (w2, w1, w0)]
        for dot, dash, sep in perms:
            res_m = decode_morse_tokens(words, dot, dash, sep)
            if len(res_m) >= 3 and res_m.count("?") / len(res_m) < 0.25:
                print(f"  [✔] Морзе ({dot}='.', {dash}='-', {sep}=sep): {res_m}")

    # 5. Акростихи и длины слов
    if len(words) >= 6:
        first_letters = "".join(w[0] for w in words if w)
        last_letters = "".join(w[-1] for w in words if w)
        print("\n[*] Проверка акростихов:")
        print(f"  Первые буквы слов:    {first_letters[:120]}")
        print(f"  Последние буквы слов: {last_letters[:120]}")

        word_lens = [len(w) for w in words]
        if all(32 <= ln <= 126 for ln in word_lens):
            print(f"  Длины слов как ASCII: {bytes(word_lens).decode('ascii')[:120]}")

    if len(lines) >= 5:
        print(f"  Первые буквы строк:   {''.join(ln.strip()[0] for ln in lines if ln.strip())[:120]}")

    # 6. Частотный анализ букв + автоматический подбор Цезаря
    letters_only = [c.lower() for c in text if "a" <= c.lower() <= "z"]
    if len(letters_only) >= 10:
        freq_str = ", ".join(f"{ch}:{cnt}" for ch, cnt in Counter(letters_only).most_common(5))
        print(f"\n[*] Топ-5 частых букв: {freq_str}")

        best_caesar = max(
            ((shift, op_rot(data, shift)) for shift in range(1, 26)),
            key=lambda item: score_bytes(item[1]),
        )
        if score_bytes(best_caesar[1]) > score_bytes(data) + 2.0:
            print(f"  [✔] Вероятный шифр Цезаря (сдвиг +{best_caesar[0]}): {bytes_preview(best_caesar[1], 250)}")
# ==========================================
# 7. СОВРЕМЕННЫЕ ШИФРЫ (ПРИ НАЛИЧИИ КЛЮЧА)
# ==========================================

def try_modern_ciphers(data: bytes, key: bytes, iv: bytes | None = None) -> list[tuple[str, bytes]]:
    """Пытается расшифровать RC4, AES (ECB/CBC) и ChaCha20 при наличии ключа."""
    results: list[tuple[str, bytes]] = []
    try:
        rc4_out = op_rc4(data, key)
        if score_bytes(rc4_out) > 0:
            results.append(("RC4", rc4_out))
    except Exception:
        pass

    try:
        from Crypto.Cipher import AES, ChaCha20  # type: ignore

        k_padded = key.ljust(16, b"\x00")[:16] if len(key) <= 16 else key.ljust(32, b"\x00")[:32]
        if len(data) % 16 == 0:
            try:
                pt = AES.new(k_padded, AES.MODE_ECB).decrypt(data)
                if score_bytes(pt) > 0:
                    results.append(("AES-ECB", pt))
            except Exception:
                pass
            if iv and len(iv) == 16:
                try:
                    pt = AES.new(k_padded, AES.MODE_CBC, iv=iv).decrypt(data)
                    if score_bytes(pt) > 0:
                        results.append(("AES-CBC", pt))
                except Exception:
                    pass
        if iv and len(iv) in (8, 12):
            try:
                pt = ChaCha20.new(key=key.ljust(32, b"\x00")[:32], nonce=iv).decrypt(data)
                if score_bytes(pt) > 0:
                    results.append(("ChaCha20", pt))
            except Exception:
                pass
    except ImportError:
        pass

    return results


# ==========================================
# 8. РЕЖИМ XOR (1-BYTE, CRIB DRAGGING, ХЭММИНГ)
# ==========================================

def hamming_distance(b1: bytes, b2: bytes) -> int:
    return sum(bin(x ^ y).count("1") for x, y in zip(b1, b2))


def mode_xor(data: bytes, crib: str | None = None, top_n: int = 5) -> None:
    print("=" * 20 + " АНАЛИЗАТОР XOR " + "=" * 20)

    if crib:
        crib_bytes = crib.encode("utf-8")
        print(f"[*] Ищу повторяющийся ключ по префиксу '{crib}'...")
        for offset in range(min(len(data) - len(crib_bytes) + 1, 64)):
            candidate_key = bytes(data[offset + i] ^ crib_bytes[i] for i in range(len(crib_bytes)))
            dec = op_xor_bytes(data[offset:], candidate_key)
            if score_bytes(dec) > 5:
                print(f"  [✔] Смещение {offset} | Ключ (HEX: {candidate_key.hex()} | ASCII: {bytes_preview(candidate_key, 30)}):")
                print(f"      -> {bytes_preview(dec, 200)}")

    single_results: list[tuple[float, int, bytes]] = []
    for k in range(256):
        dec = bytes(b ^ k for b in data)
        sc = score_bytes(dec)
        if sc > 0:
            single_results.append((sc, k, dec))

    single_results.sort(key=lambda x: x[0], reverse=True)
    if single_results:
        print(f"\n[*] Топ-{min(top_n, len(single_results))} однобайтовых XOR-ключей:")
        for sc, k, dec in single_results[:top_n]:
            ch = chr(k) if 32 <= k <= 126 else "."
            print(f"  Key: 0x{k:02x} ('{ch}') | Score: {sc:.2f} -> {bytes_preview(dec, 180)}")
    else:
        print("\n[*] Однобайтовый XOR не дал читаемого текста. Оцениваю длину многобайтового ключа (Хэмминг)...")
        if len(data) >= 24:
            distances: list[tuple[float, int]] = []
            for ksize in range(2, min(33, len(data) // 4)):
                chunks = [data[i:i + ksize] for i in range(0, ksize * 4, ksize)]
                pairs = [(chunks[0], chunks[1]), (chunks[1], chunks[2]), (chunks[2], chunks[3])]
                norm_dist = sum(hamming_distance(a, b) / ksize for a, b in pairs) / 3.0
                distances.append((norm_dist, ksize))
            distances.sort()
            best_sizes = ", ".join(f"{sz} байт ({d:.2f})" for d, sz in distances[:4])
            print(f"  [!] Вероятные длины ключа: {best_sizes}")


# ==========================================
# 9. РЕЖИМ HASH (ДЕТЕКТОР АЛГОРИТМОВ)
# ==========================================

HASH_PATTERNS: list[tuple[str, str, str]] = [
    (r"^[a-fA-F0-9]{32}$", "MD5 / NTLM / MD4", "0 (MD5) или 1000 (NTLM)"),
    (r"^[a-fA-F0-9]{40}$", "SHA-1 / RIPEMD-160", "100 (SHA-1)"),
    (r"^[a-fA-F0-9]{56}$", "SHA-224", "1300"),
    (r"^[a-fA-F0-9]{64}$", "SHA-256 / SHA3-256 / BLAKE2s", "1400 (SHA-256)"),
    (r"^[a-fA-F0-9]{96}$", "SHA-384", "10800"),
    (r"^[a-fA-F0-9]{128}$", "SHA-512 / SHA3-512 / Whirlpool", "1700 (SHA-512)"),
    (r"^\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}$", "bcrypt", "3200"),
    (r"^\$6\$[./A-Za-z0-9]+\$[./A-Za-z0-9]{86}$", "SHA-512 crypt (Linux /etc/shadow)", "1800"),
    (r"^\$5\$[./A-Za-z0-9]+\$[./A-Za-z0-9]{43}$", "SHA-256 crypt", "7400"),
    (r"^\$1\$[./A-Za-z0-9]+\$[./A-Za-z0-9]{22}$", "MD5 crypt", "500"),
    (r"^\$argon2(i|d|id)\$", "Argon2", "Требует John the Ripper"),
    (r"^eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*$", "JWT (JSON Web Token)", "Декодируйте Base64 части"),
]


def mode_hash(data: bytes) -> None:
    target = data.decode("utf-8", errors="replace").strip()
    print("=" * 20 + " АНАЛИЗ ХЕША / ТОКЕНА " + "=" * 20)
    print(f"[*] Входная строка ({len(target)} симв.): {target[:100]}")

    matched = False
    for regex, name, hc_mode in HASH_PATTERNS:
        if re.match(regex, target):
            matched = True
            print(f"  [✔] Возможный тип: {name}")
            print(f"      Hashcat -m:    {hc_mode}")

    if not matched:
        print("  [!] Стандартная сигнатура хеша не распознана (возможно, нестандартная соль или шифротекст).")
# ==========================================
# 10. РЕЖИМ FULL (КОМБАЙН ВСЕХ МЕТОДОВ)
# ==========================================

def mode_full(
    data: bytes,
    max_depth: int = 4,
    flag_regex: str = DEFAULT_FLAG_RE,
    key: str | None = None,
    iv: str | None = None,
    crib: str | None = None,
) -> None:
    """Запускает полный аудит: Analise + Hash + Magic + XOR + Modern Ciphers."""
    print("#" * 60)
    print("  ЗАПУСК ПОЛНОГО АНАЛИЗА (CPT FULL MODE)")
    print("#" * 60 + "\n")

    mode_analise(data)
    print()

    if len(data.strip().splitlines()) == 1 and len(data.strip()) <= 512:
        mode_hash(data)
        print()

    mode_magic(data, max_depth=max_depth, flag_regex=flag_regex, top_n=3)
    print()

    mode_xor(data, crib=crib, top_n=3)

    if key:
        print("\n" + "=" * 20 + f" ПРОВЕРКА С КЛЮЧОМ '{key}' " + "=" * 20)
        key_bytes = parse_key_bytes(key)
        iv_bytes = parse_key_bytes(iv) if iv else None

        try:
            vig = op_vigenere_decrypt(data, key)
            if score_bytes(vig) > 0:
                print(f"  [✔] Vigenere: {bytes_preview(vig, 200)}")
        except Exception:
            pass

        for cipher_name, pt in try_modern_ciphers(data, key_bytes, iv_bytes):
            print(f"  [✔] {cipher_name}: {bytes_preview(pt, 200)}")


# ==========================================
# 11. ТОЧКА ВХОДА CLI (MAIN)
# ==========================================

def main() -> None:
    parser = argparse.ArgumentParser(
        prog="cpt",
        description="Crypto CLI (cpt) — универсальный CTF-комбайн (Magic, Manual, Analise, XOR, Hash, Full)",
    )
    parser.add_argument(
        "--install-alias",
        nargs="?",
        const="cpt",
        metavar="NAME",
        help="Прописать alias в ~/.zshrc или ~/.bashrc (по умолчанию: cpt)",
    )

    subparsers = parser.add_subparsers(dest="mode", help="Режим работы")

    def add_common_io(p: argparse.ArgumentParser) -> None:
        p.add_argument("input", nargs="?", help="Входная строка (или передайте через -f / stdin)")
        p.add_argument("-f", "--file", type=Path, help="Путь к файлу с шифротекстом")

    p_magic = subparsers.add_parser("magic", help="Рекурсивный авто-обход кодировок и классических шифров")
    add_common_io(p_magic)
    p_magic.add_argument("-d", "--depth", type=int, default=4, help="Глубина рекурсии (по умолчанию: 4)")
    p_magic.add_argument("-g", "--grep", default=DEFAULT_FLAG_RE, help="Регулярка флага")
    p_magic.add_argument("-o", "--output", type=Path, help="Сохранить лучший результат в файл")

    p_manual = subparsers.add_parser("manual", help="Ручной конвейер операций (как Recipe в CyberChef)")
    add_common_io(p_manual)
    p_manual.add_argument("-r", "--recipe", required=True, help="Цепочка шагов: 'from_hex -> xor:0x42 -> from_b64'")
    p_manual.add_argument("-o", "--output", type=Path, help="Сохранить итог в файл")

    p_analise = subparsers.add_parser("analise", help="Эвристический анализ структуры, энтропии и стего-текста")
    add_common_io(p_analise)

    p_xor = subparsers.add_parser("xor", help="1-byte брутфорс, Crib-dragging и оценка длины ключа XOR")
    add_common_io(p_xor)
    p_xor.add_argument("-c", "--crib", help="Известный кусок открытого текста (например: 'flag{')")

    p_hash = subparsers.add_parser("hash", help="Определение типа хеша и генерация флагов для hashcat")
    add_common_io(p_hash)

    p_full = subparsers.add_parser("full", help="Полный прогон по всем алгоритмам и эвристикам сразу")
    add_common_io(p_full)
    p_full.add_argument("-d", "--depth", type=int, default=4, help="Глубина Magic-обхода")
    p_full.add_argument("-g", "--grep", default=DEFAULT_FLAG_RE, help="Регулярка флага")
    p_full.add_argument("-k", "--key", help="Ключ для проверки Виженера, RC4, AES, ChaCha20")
    p_full.add_argument("--iv", help="IV / Nonce (в hex вида 0x... или строкой) для AES-CBC / ChaCha20")
    p_full.add_argument("-c", "--crib", help="Известный префикс флага для XOR Crib-dragging")

    args = parser.parse_args()

    if args.install_alias:
        install_shell_alias(args.install_alias)
        if not args.mode:
            return

    if not args.mode:
        parser.print_help()
        sys.exit(0)

    raw_data = load_input_bytes(args.input, args.file)

    if args.mode == "magic":
        mode_magic(raw_data, max_depth=args.depth, flag_regex=args.grep, output_file=args.output)
    elif args.mode == "manual":
        mode_manual(raw_data, recipe=args.recipe, output_file=args.output)
    elif args.mode == "analise":
        mode_analise(raw_data)
    elif args.mode == "xor":
        mode_xor(raw_data, crib=args.crib)
    elif args.mode == "hash":
        mode_hash(raw_data)
    elif args.mode == "full":
        mode_full(
            raw_data,
            max_depth=args.depth,
            flag_regex=args.grep,
            key=args.key,
            iv=args.iv,
            crib=args.crib,
        )


if __name__ == "__main__":
    main()
