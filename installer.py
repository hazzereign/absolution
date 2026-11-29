#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bemylover installer  ♥
Instala o modpack NeoForge 1.21.1 de https://github.com/hazzereign/bemylover
(versão e link de download vêm do version.txt do repositório) em qualquer launcher (.minecraft, SKLauncher, TLauncher, Freesm, Prism...).

Só usa a biblioteca padrão do Python 3.9+ (nada de pip install).

    python bemylover_installer.py            # modo interativo
    python bemylover_installer.py --check    # só checa atualizações
    python bemylover_installer.py --update   # atualiza tudo que já foi instalado

Dica: defina GITHUB_TOKEN se bater no limite de requisições da API do GitHub.
"""
from __future__ import annotations

import argparse
import atexit
import hashlib
import html as htmllib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# ───────────────────────────── configuração ─────────────────────────────
REPO = "hazzereign/bemylover"
APP_NAME = "bemylover"
APP_VERSION = "1.0.0"
TARGET_MC = "1.21.1"
API = "https://api.github.com"
VERSION_URL = f"https://raw.githubusercontent.com/{REPO}/refs/heads/main/version.txt"
MANIFEST = ".bemylover.json"  # fica dentro da pasta mods, controla o que foi instalado

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"

# ───────────────────────────── terminal / estilo ─────────────────────────
ESC = "\x1b["


def _setup_terminal() -> None:
    if IS_WIN:
        try:
            import ctypes

            k32 = ctypes.windll.kernel32
            handle = k32.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if k32.GetConsoleMode(handle, ctypes.byref(mode)):
                k32.SetConsoleMode(handle, mode.value | 0x0004)  # VT processing
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


_setup_terminal()
TTY = sys.stdout.isatty() and sys.stdin.isatty()
COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _sgr(code: str) -> str:
    return f"{ESC}{code}m" if COLOR else ""


RESET, BOLD, DIM = _sgr("0"), _sgr("1"), _sgr("2")

PINK = (244, 114, 182)
VIOLET = (167, 139, 250)
GREEN = (134, 239, 172)
YELLOW = (253, 224, 71)
RED = (248, 113, 113)
GRAY = (148, 163, 184)
WHITE = (241, 245, 249)
TRACK = (63, 63, 90)


def fg(r: int, g: int, b: int) -> str:
    return f"{ESC}38;2;{r};{g};{b}m" if COLOR else ""


def paint(text: str, color: tuple, bold: bool = False) -> str:
    if not COLOR:
        return text
    return f"{BOLD if bold else ''}{fg(*color)}{text}{RESET}"


def dim(text: str) -> str:
    return f"{DIM}{text}{RESET}" if COLOR else text


def lerp(a: tuple, b: tuple, t: float) -> tuple:
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))  # type: ignore[return-value]


def gradient(text: str, c1: tuple = PINK, c2: tuple = VIOLET) -> str:
    if not COLOR:
        return text
    n = max(len(text) - 1, 1)
    return "".join(f"{fg(*lerp(c1, c2, i / n))}{ch}" for i, ch in enumerate(text)) + RESET


def term_width() -> int:
    return max(44, min(shutil.get_terminal_size((80, 24)).columns, 100))


def clip(s: str, width: int) -> str:
    if width <= 1:
        return ""
    return s if len(s) <= width else s[: width - 1] + "…"


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def hide_cursor() -> None:
    if TTY:
        sys.stdout.write(f"{ESC}?25l")
        sys.stdout.flush()


def show_cursor() -> None:
    if sys.stdout.isatty():
        sys.stdout.write(f"{ESC}?25h")
        sys.stdout.flush()


atexit.register(show_cursor)


def ok(msg: str) -> None:
    print(f"  {paint('✔', GREEN, True)} {msg}")


def warn(msg: str) -> None:
    print(f"  {paint('⚠', YELLOW, True)} {msg}")


def fail(msg: str) -> None:
    print(f"  {paint('✖', RED, True)} {msg}")


def info(msg: str) -> None:
    print(f"  {paint('◆', VIOLET, True)} {msg}")


def banner() -> None:
    w = min(term_width(), 60)
    inner = w - 2
    title = "♥  b e m y l o v e r  ♥"
    sub = f"installer de mods · NeoForge {TARGET_MC}"

    def row(text: str, painter) -> str:
        left = (inner - len(text)) // 2
        right = inner - len(text) - left
        return gradient("│") + " " * left + painter(text) + " " * right + gradient("│")

    print()
    print(gradient("╭" + "─" * inner + "╮"))
    print(row(title, lambda t: gradient(t, PINK, VIOLET)))
    print(row(sub, dim))
    print(gradient("╰" + "─" * inner + "╯"))
    print()


def panel(lines: list[str], color: tuple = VIOLET) -> None:
    plain = [re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", ln) for ln in lines]
    width = min(max((len(p) for p in plain), default=10), term_width() - 6)
    print(paint("  ╭" + "─" * (width + 2) + "╮", color))
    for ln, p in zip(lines, plain):
        pad = max(width - len(p), 0)
        print(f"{paint('  │', color)} {ln}{' ' * pad} {paint('│', color)}")
    print(paint("  ╰" + "─" * (width + 2) + "╯", color))


# ───────────────────────────── entrada de teclado ────────────────────────
def read_key() -> str:
    """Devolve 'up','down','left','right','enter','esc','home','end' ou o caractere digitado."""
    if IS_WIN:
        import msvcrt

        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            return {"H": "up", "P": "down", "K": "left", "M": "right", "G": "home", "O": "end"}.get(
                msvcrt.getwch(), ""
            )
        if ch in ("\r", "\n"):
            return "enter"
        if ch == "\x1b":
            return "esc"
        if ch == "\x03":
            raise KeyboardInterrupt
        return ch

    import select
    import termios
    import tty

    fd = sys.stdin.fileno()

    def rd(n: int = 1) -> bytes:
        return os.read(fd, n)

    def ready(t: float = 0.05) -> bool:
        return bool(select.select([fd], [], [], t)[0])

    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        b = rd()
        if b == b"\x03":
            raise KeyboardInterrupt
        if b in (b"\r", b"\n"):
            return "enter"
        if b == b"\x1b":
            if not ready():
                return "esc"
            seq = rd()
            if seq in (b"[", b"O") and ready():
                seq += rd()
                while seq.startswith(b"[") and seq[-1:] in b"0123456789;" and ready(0.01):
                    seq += rd()
            return {
                b"[A": "up", b"OA": "up", b"[B": "down", b"OB": "down",
                b"[C": "right", b"OC": "right", b"[D": "left", b"OD": "left",
                b"[H": "home", b"OH": "home", b"[F": "end", b"OF": "end",
                b"[1~": "home", b"[4~": "end",
            }.get(seq, "")
        if b[0] >= 0xC0:  # caractere UTF-8 multibyte
            extra = 1 if b[0] < 0xE0 else 2 if b[0] < 0xF0 else 3
            b += rd(extra)
        return b.decode("utf-8", "ignore")
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


@dataclass
class Opt:
    label: str
    hint: str = ""
    badge: str = ""
    badge_color: tuple = GREEN
    value: object = None


def _select_plain(title: str, opts: list[Opt], back: bool) -> Optional[int]:
    print(f"\n{title}")
    for i, o in enumerate(opts, 1):
        print(f"  {i}) {o.label}  {o.hint}")
    while True:
        try:
            s = input("> ").strip().lower()
        except EOFError:
            return None
        if s.isdigit() and 1 <= int(s) <= len(opts):
            return int(s) - 1
        if back and s in ("", "q", "0"):
            return None


def select(title: str, opts: list[Opt], subtitle: str = "", back: bool = True) -> Optional[int]:
    """Menu com setas. Retorna o índice escolhido, ou None se o usuário voltou (Esc / ←)."""
    if not opts:
        return None
    if not TTY:
        return _select_plain(title, opts, back)

    n = len(opts)
    page = max(3, min(n, 10, shutil.get_terminal_size((80, 24)).lines - 9))
    width = term_width() - 2
    idx = top = prev = 0
    hide_cursor()
    try:
        while True:
            top = min(top, idx)
            if idx >= top + page:
                top = idx - page + 1

            lines = [f" {paint('?', PINK, True)} {BOLD}{title}{RESET}" + (f"  {dim(subtitle)}" if subtitle else "")]
            lines.append(dim("   ↑ mais") if top > 0 else "")
            for i in range(top, min(top + page, n)):
                o = opts[i]
                badge = f"  {o.badge}" if o.badge else ""
                avail = width - 5 - len(badge)
                label = clip(o.label, avail)
                rest = avail - len(label) - 2
                hint = ("  " + clip(o.hint, rest)) if (o.hint and rest > 6) else ""
                badge_txt = paint(badge, o.badge_color) if badge else ""
                if i == idx:
                    lines.append(f" {paint('❯', PINK, True)} {paint(label, WHITE, True)}{dim(hint)}{badge_txt}")
                else:
                    lines.append(f"   {label}{dim(hint)}{badge_txt}")
            lines.extend([""] * (page - (min(top + page, n) - top)))
            lines.append(dim("   ↓ mais") if top + page < n else "")
            lines.append(dim("   ↑/↓ navegar · Enter confirmar" + (" · Esc voltar" if back else "")))

            if prev:
                sys.stdout.write(f"{ESC}{prev}F")
            for ln in lines:
                sys.stdout.write(f"{ESC}2K{ln}\n")
            sys.stdout.flush()
            prev = len(lines)

            key = read_key()
            if key in ("up", "k"):
                idx = (idx - 1) % n
            elif key in ("down", "j"):
                idx = (idx + 1) % n
            elif key == "home":
                idx = 0
            elif key == "end":
                idx = n - 1
            elif key in ("enter", "right", " "):
                break
            elif back and key in ("esc", "left", "q", "\x7f", "\x08"):
                idx = -1
                break
    finally:
        sys.stdout.write(f"{ESC}{prev}F{ESC}J" if prev else "")
        show_cursor()

    if idx < 0:
        return None
    print(f" {paint('✔', GREEN, True)} {title} {paint('›', GRAY)} {paint(opts[idx].label, WHITE, True)}")
    return idx


def ask(prompt: str) -> str:
    try:
        return input(f" {paint('?', PINK, True)} {prompt} {paint('›', GRAY)} ").strip().strip('"')
    except EOFError:
        return ""


class Spinner:
    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, text: str) -> None:
        self.text = text
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _run(self) -> None:
        i = 0
        while not self._stop.is_set():
            color = lerp(PINK, VIOLET, (i % 10) / 9)
            sys.stdout.write(f"\r{ESC}2K  {fg(*color)}{self.FRAMES[i % 10]}{RESET} {self.text}")
            sys.stdout.flush()
            i += 1
            time.sleep(0.08)

    def __enter__(self) -> "Spinner":
        if TTY:
            hide_cursor()
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        else:
            print(self.text)
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join()
            sys.stdout.write(f"\r{ESC}2K")
            show_cursor()


def bar(frac: float, width: int) -> str:
    frac = min(max(frac, 0.0), 1.0)
    filled = int(round(frac * width))
    if not COLOR:
        return "#" * filled + "-" * (width - filled)
    done = "".join(f"{fg(*lerp(PINK, VIOLET, i / max(width - 1, 1)))}█" for i in range(filled))
    return done + fg(*TRACK) + "░" * (width - filled) + RESET


class Progress:
    """Barra dupla: progresso geral + arquivo atual."""

    def __init__(self, total: int) -> None:
        self.total = total
        self.done = 0
        self.name = ""
        self.got = 0
        self.size = 0
        self.cur = 0.0
        self.bytes = 0
        self.t0 = time.time()
        self._drawn = False
        self._last = 0.0

    def begin(self, name: str) -> None:
        self.name, self.got, self.size, self.cur = name, 0, 0, 0.0
        if not TTY:
            print(f"  ↓ {name}")
        self.render(True)

    def tick(self, got: int, size: int, delta: int) -> None:
        self.bytes += delta
        self.got, self.size = got, size
        self.cur = got / size if size else 0.0
        self.render()

    def end_item(self) -> None:
        self.done += 1
        self.cur = 0.0
        self.render(True)

    def render(self, force: bool = False) -> None:
        if not TTY:
            return
        now = time.monotonic()
        if not force and now - self._last < 0.05:
            return
        self._last = now
        w = term_width()
        overall = (self.done + self.cur) / self.total if self.total else 1.0
        speed = self.bytes / max(time.time() - self.t0, 0.001)
        l1 = f"  {bar(overall, 30)} {int(overall * 100):3d}%  {self.done}/{self.total}  {dim(human(speed) + '/s')}"
        sizes = f"  {human(self.got)} / {human(self.size)}" if self.size else (f"  {human(self.got)}" if self.got else "")
        l2 = f"  {dim('↳')} {clip(self.name, w - 36)}{dim(sizes)}"
        if self._drawn:
            sys.stdout.write(f"{ESC}2F")
        sys.stdout.write(f"{ESC}2K{l1}\n{ESC}2K{l2}\n")
        sys.stdout.flush()
        self._drawn = True

    def close(self) -> None:
        if TTY and self._drawn:
            sys.stdout.write(f"{ESC}2F{ESC}J")
            sys.stdout.flush()


# ───────────────────────────── GitHub / modpack ──────────────────────────
class FriendlyError(Exception):
    """Erro que pode ser mostrado direto pro usuário."""


class IntegrityError(Exception):
    pass


@dataclass
class RemoteFile:
    name: str
    url: str
    size: int
    fp: str  # muda sempre que o conteúdo muda
    sha256: Optional[str] = None
    git_sha: Optional[str] = None


@dataclass
class RemotePack:
    label: str  # versão (linha 1 do version.txt)
    links: list[str]  # links de download (linhas 2+ do version.txt)
    extras: list[RemoteFile] = field(default_factory=list)  # downloads externos (Google Drive etc.)
    direct: list[RemoteFile] = field(default_factory=list)  # .jar da pasta mods/ do repo (resolvido na instalação)
    resolved: bool = False

    @property
    def fp(self) -> str:
        """Identidade da versão: só muda quando o version.txt muda."""
        return hashlib.sha1((self.label + "\n" + "\n".join(self.links)).encode()).hexdigest()[:12]

    @property
    def count_label(self) -> str:
        n = len(self.extras)
        return f"{n} download(s) externo(s) + mods do repositório" if n else "mods do repositório"


_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())  # o Drive usa cookies no aviso de vírus


def http_open(url: str, accept: Optional[str] = None):
    headers = {"User-Agent": f"{APP_NAME}-installer/{APP_VERSION}"}
    if accept:
        headers["Accept"] = accept
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token and urllib.parse.urlparse(url).hostname == "api.github.com":
        headers["Authorization"] = f"Bearer {token}"
    return _OPENER.open(urllib.request.Request(url, headers=headers), timeout=30)


def api_json(path: str):
    try:
        with http_open(API + path, "application/vnd.github+json") as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        if e.code in (403, 429):
            raise FriendlyError(
                "O GitHub limitou as requisições (muitas consultas em pouco tempo).\n"
                "Espere um pouco ou defina a variável de ambiente GITHUB_TOKEN."
            )
        raise FriendlyError(f"O GitHub respondeu com erro {e.code}.")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise FriendlyError("Não consegui falar com o GitHub. Verifique sua conexão com a internet.")


def safe_name(name: str) -> str:
    base = Path(name.replace("\\", "/")).name
    return re.sub(r'[<>:"|?*]', "_", base)


def drive_id(url: str) -> Optional[str]:
    u = urllib.parse.urlparse(url)
    if u.hostname not in ("drive.google.com", "docs.google.com", "drive.usercontent.google.com"):
        return None
    m = re.search(r"/d/([\w-]+)", u.path)
    if m:
        return m.group(1)
    return (urllib.parse.parse_qs(u.query).get("id") or [None])[0]


def fetch_pack() -> RemotePack:
    """Lê o version.txt do repositório: linha 1 = versão, linhas seguintes = links de download."""
    try:
        with http_open(f"{VERSION_URL}?t={int(time.time())}") as r:  # ?t= fura o cache do raw.githubusercontent
            text = r.read().decode("utf-8-sig", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise FriendlyError("Não achei o version.txt no repositório.")
        raise FriendlyError(f"O GitHub respondeu com erro {e.code} ao ler o version.txt.")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise FriendlyError("Não consegui falar com o GitHub. Verifique sua conexão com a internet.")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise FriendlyError("O version.txt está vazio (linha 1 = versão, linha 2 = link de download).")
    label = lines[0]
    links = [ln for ln in lines[1:] if ln.lower().startswith("https://")]
    extras = []
    for ln in links:
        fid = drive_id(ln)
        extras.append(RemoteFile(f"drive-{fid}" if fid else safe_name(urllib.parse.urlparse(ln).path) or "download", ln, 0, f"{label}:{fid or ln}"))
    return RemotePack(label, links, extras)


def load_repo_mods(pack: RemotePack) -> None:
    """Lista os .jar que estão numa pasta mods/ do repositório (os que cabem no limite do GitHub)."""
    if pack.resolved:
        return
    meta = api_json(f"/repos/{REPO}")
    if not meta:
        raise FriendlyError(f"Repositório {REPO} não encontrado (ou está privado).")
    branch = meta.get("default_branch", "main")
    tree = api_json(f"/repos/{REPO}/git/trees/{urllib.parse.quote(branch)}?recursive=1")
    for e in (tree or {}).get("tree", []):
        if e.get("type") != "blob":
            continue
        path, parts = e["path"], e["path"].lower().split("/")
        if parts[-1].endswith(".jar") and "mods" in parts[:-1]:
            url = f"https://raw.githubusercontent.com/{REPO}/{urllib.parse.quote(branch)}/{urllib.parse.quote(path)}"
            pack.direct.append(RemoteFile(safe_name(path), url, int(e.get("size", 0)), e["sha"], git_sha=e["sha"]))
    pack.resolved = True


def parse_filename(headers) -> str:
    cd = headers.get("Content-Disposition", "") or ""
    m = re.search(r"filename\*=(?:UTF-8|utf-8)''([^;]+)", cd)
    if m:
        return urllib.parse.unquote(m.group(1))
    m = re.search(r'filename="?([^";]+)"?', cd)
    return m.group(1) if m else ""


def open_download(url: str):
    """Abre o download. Para o Google Drive, passa pelo aviso 'não foi possível verificar vírus' (arquivos grandes)."""
    fid = drive_id(url)
    if fid:
        url = f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"
    for _ in range(3):
        r = http_open(url)
        if not (r.headers.get("Content-Type") or "").startswith("text/html"):
            return r
        page = r.read(2_000_000).decode("utf-8", "replace")
        r.close()
        m = re.search(r'<form[^>]+action="([^"]+)"', page)
        action = htmllib.unescape(m.group(1)) if m else ""
        if not m or "accounts.google.com" in action:
            low = page.lower()
            if "quota" in low or "too many users" in low:
                raise FriendlyError("O Google Drive bloqueou o download por excesso de acessos. Tente de novo mais tarde.")
            raise FriendlyError(
                "O Google Drive não liberou o arquivo.\n"
                "Confira se o compartilhamento está como 'Qualquer pessoa com o link'."
            )
        params = {k: htmllib.unescape(v) for k, v in re.findall(r'<input[^>]+name="([^"]+)"[^>]+value="([^"]*)"', page)}
        url = action + ("&" if "?" in action else "?") + urllib.parse.urlencode(params)
    raise FriendlyError("Não consegui passar pela página de confirmação do Google Drive.")


def fetch_extra(rf: RemoteFile, tmp: Path, cb) -> str:
    """Baixa um link externo para 'tmp' e devolve o nome do arquivo informado pelo servidor."""
    last: Optional[Exception] = None
    for attempt in range(3):
        try:
            with open_download(rf.url) as r:
                fname = parse_filename(r.headers) or Path(urllib.parse.urlparse(rf.url).path).name
                length = int(r.headers.get("Content-Length") or 0)
                got = 0
                with open(tmp, "wb") as out:
                    while True:
                        chunk = r.read(64 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        got += len(chunk)
                        cb(got, length, len(chunk))
            if length and got != length:
                raise IntegrityError("download incompleto")
            return fname
        except FriendlyError:
            raise
        except (urllib.error.URLError, OSError, IntegrityError, TimeoutError) as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise FriendlyError(f"Falha ao baixar o arquivo do link: {last}")


MOD_MARKERS = ("META-INF/neoforge.mods.toml", "META-INF/mods.toml")


def place_download(tmp: Path, fname: str, mods_dir: Path) -> list[str]:
    """Coloca o baixado na pasta mods: um mod .jar vai direto; um .zip tem os .jar de dentro extraídos."""
    if not zipfile.is_zipfile(tmp):
        raise FriendlyError("O arquivo baixado não é um .jar nem um .zip válido (confira o link no version.txt).")
    name = safe_name(fname) if fname else ""
    with zipfile.ZipFile(tmp) as zf:
        if zf.testzip() is not None:
            raise FriendlyError("O arquivo baixado veio corrompido. Tente de novo.")
        if name.lower().endswith(".jar") or any(m in zf.namelist() for m in MOD_MARKERS):
            if not name.lower().endswith(".jar"):
                name = (Path(name).stem or "bemylover-extra") + ".jar"
            part = mods_dir / (name + ".part")
            shutil.copyfile(tmp, part)
            os.replace(part, mods_dir / name)
            return [name]
        placed: list[str] = []
        for m in zf.infolist():
            if m.is_dir() or not m.filename.lower().endswith(".jar") or m.filename.startswith("__MACOSX"):
                continue
            jar = safe_name(m.filename)
            part = mods_dir / (jar + ".part")
            with zf.open(m) as src, open(part, "wb") as dst:
                shutil.copyfileobj(src, dst)
            os.replace(part, mods_dir / jar)
            placed.append(jar)
    if not placed:
        raise FriendlyError("O .zip baixado não tem nenhum .jar dentro.")
    return placed


def _fetch_once(url: str, dest: Path, size_hint: int, cb, sha256: Optional[str], git_sha: Optional[str]) -> None:
    part = dest.with_name(dest.name + ".part")
    h256 = hashlib.sha256()
    hgit = hashlib.sha1(f"blob {size_hint}\0".encode())
    got = 0
    try:
        with http_open(url) as r, open(part, "wb") as out:
            length = int(r.headers.get("Content-Length") or 0)
            total = length or size_hint
            while True:
                chunk = r.read(64 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                h256.update(chunk)
                hgit.update(chunk)
                got += len(chunk)
                cb(got, total, len(chunk))
        if length and got != length:
            raise IntegrityError("download incompleto")
        if sha256 and h256.hexdigest().lower() != sha256.lower():
            raise IntegrityError("checksum SHA-256 não confere")
        if git_sha and got == size_hint and hgit.hexdigest() != git_sha:
            raise IntegrityError("checksum do arquivo não confere")
        os.replace(part, dest)
    except BaseException:
        try:
            part.unlink()
        except OSError:
            pass
        raise


def fetch_to_file(rf: RemoteFile, dest: Path, cb) -> None:
    last: Optional[Exception] = None
    for attempt in range(3):
        try:
            return _fetch_once(rf.url, dest, rf.size, cb, rf.sha256, rf.git_sha)
        except (urllib.error.URLError, OSError, IntegrityError, TimeoutError) as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise FriendlyError(f"Falha ao baixar {rf.name}: {last}")


# ───────────────────────────── manifest / config ─────────────────────────
def load_manifest(mods_dir: Path) -> Optional[dict]:
    try:
        return json.loads((mods_dir / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_manifest(mods_dir: Path, data: dict) -> None:
    (mods_dir / MANIFEST).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def config_path() -> Path:
    base = Path(os.environ.get("APPDATA", Path.home())) if IS_WIN else Path.home() / ".config"
    return base / APP_NAME / "config.json"


def load_installs() -> list[dict]:
    try:
        return json.loads(config_path().read_text(encoding="utf-8")).get("installs", [])
    except (OSError, ValueError):
        return []


def remember_install(launcher: str, instance: Optional[str], mods_dir: Path) -> None:
    installs = [i for i in load_installs() if i.get("mods_dir") != str(mods_dir)]
    installs.append({"launcher": launcher, "instance": instance, "mods_dir": str(mods_dir)})
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"installs": installs}, indent=2, ensure_ascii=False), encoding="utf-8")


def install_status(inst: dict, pack: RemotePack) -> tuple[str, str]:
    """('ok'|'outdated'|'missing', versão instalada)"""
    mods = Path(inst["mods_dir"])
    if not mods.is_dir():
        return "missing", ""
    m = load_manifest(mods)
    if not m:
        return "missing", ""
    gone = [n for n in m.get("files", {}) if not (mods / n).exists()]
    if m.get("pack_fp") != pack.fp or gone:
        return "outdated", m.get("version", "?")
    return "ok", m.get("version", "?")


def inst_title(inst: dict) -> str:
    return inst["launcher"] + (f" › {inst['instance']}" if inst.get("instance") else "")


# ───────────────────────────── detecção de launchers ─────────────────────
KNOWN = {
    ".minecraft": "Minecraft Launcher (oficial)",
    ".sklauncher": "SKLauncher",
    ".tlauncher": "TLauncher",
    "freesmlauncher": "FreesmLauncher",
    "prismlauncher": "Prism Launcher",
    "polymc": "PolyMC",
    "multimc": "MultiMC",
    "atlauncher": "ATLauncher",
    "gdlauncher_carbon": "GDLauncher",
    "gdlauncher": "GDLauncher",
    "modrinthapp": "Modrinth App",
    "com.modrinth.theseus": "Modrinth App",
    "curseforge": "CurseForge",
    "legacylauncher": "Legacy Launcher",
    "elyprismlauncher": "ElyPrism Launcher",
    ".technic": "Technic Launcher",
}


@dataclass
class Launcher:
    name: str
    root: Path
    instances: Optional[Path] = None
    n_instances: int = 0


def find_child(d: Path, name_lower: str) -> Optional[Path]:
    try:
        for p in d.iterdir():
            if p.name.lower() == name_lower and p.is_dir():
                return p
    except OSError:
        pass
    return None


def search_roots() -> list[Path]:
    env, home = os.environ, Path.home()
    roots: list[Path] = []
    if IS_WIN:
        roots += [Path(env[k]) for k in ("APPDATA", "LOCALAPPDATA") if env.get(k)]
        roots.append(home)
    elif IS_MAC:
        roots += [home / "Library" / "Application Support", home]
    else:
        roots += [Path(env.get("XDG_DATA_HOME", home / ".local" / "share")), home / ".config", home]
        flat = home / ".var" / "app"
        if flat.is_dir():
            roots += [d / "data" for d in flat.iterdir() if (d / "data").is_dir()]
    seen, out = set(), []
    for r in roots:
        if r.is_dir() and str(r) not in seen:
            seen.add(str(r))
            out.append(r)
    return out


def looks_like_instance(p: Path) -> bool:
    return any((p / n).exists() for n in ("minecraft", ".minecraft", "mods", "instance.cfg", "mmc-pack.json", "minecraftinstance.json"))


def find_instances_dir(d: Path, known: bool) -> Optional[Path]:
    names = ("instances", "profiles") if known else ("instances",)
    for base in (d, d / "minecraft", d / "data"):
        if not base.is_dir():
            continue
        for nm in names:
            c = find_child(base, nm)
            if c:
                return c
    return None


def list_instances(inst_dir: Path) -> list[Path]:
    try:
        kids = [p for p in inst_dir.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))]
    except OSError:
        return []
    return sorted(kids, key=lambda p: p.name.lower())


def classify(d: Path) -> Optional[Launcher]:
    known = KNOWN.get(d.name.lower())
    inst_dir = find_instances_dir(d, bool(known))
    n = 0
    if inst_dir:
        kids = list_instances(inst_dir)
        n = len(kids) if known else sum(looks_like_instance(k) for k in kids)
    flat = bool(find_child(d, "mods")) or (bool(find_child(d, "versions")) and bool(find_child(d, "libraries") or find_child(d, "assets")))
    if known or n > 0 or flat:
        if not known and n == 0 and d.name == APP_NAME:
            return None
        return Launcher(known or d.name, d, inst_dir if n > 0 or known else None, n)
    return None


def detect_launchers() -> list[Launcher]:
    found: dict[str, Launcher] = {}
    for root in search_roots():
        try:
            entries = [e for e in root.iterdir() if e.is_dir()]
        except OSError:
            continue
        for d in entries:
            if d.name == APP_NAME:
                continue
            try:
                lau = classify(d)
            except OSError:
                lau = None
            if lau and str(lau.root) not in found:
                found[str(lau.root)] = lau
    return sorted(found.values(), key=lambda l: (l.name.lower(), str(l.root)))


def pretty_path(p: Path) -> str:
    s = str(p)
    for var in ("APPDATA", "LOCALAPPDATA"):
        v = os.environ.get(var)
        if v and s.lower().startswith(v.lower()):
            return f"%{var}%" + s[len(v):]
    home = str(Path.home())
    return "~" + s[len(home):] if s.startswith(home) else s


def describe_instance(p: Path) -> tuple[str, Optional[bool]]:
    """(texto 'MC · loader', compatível com NeoForge 1.21.1? ou None se não deu pra saber)"""
    mc, loader = None, None
    try:
        mmc = p / "mmc-pack.json"
        cf = p / "minecraftinstance.json"
        if mmc.exists():
            labels = {
                "net.neoforged": "NeoForge",
                "net.minecraftforge": "Forge",
                "net.fabricmc.fabric-loader": "Fabric",
                "org.quiltmc.quilt-loader": "Quilt",
            }
            for c in json.loads(mmc.read_text(encoding="utf-8")).get("components", []):
                if c.get("uid") == "net.minecraft":
                    mc = c.get("version")
                elif c.get("uid") in labels:
                    loader = (labels[c["uid"]], c.get("version", ""))
        elif cf.exists():
            data = json.loads(cf.read_text(encoding="utf-8"))
            mc = data.get("gameVersion")
            bml = (data.get("baseModLoader") or {}).get("name", "")
            if bml:
                kind, _, ver = bml.partition("-")
                loader = (kind.capitalize().replace("Neoforge", "NeoForge"), ver)
    except (OSError, ValueError):
        pass
    if not (mc or loader):
        return "", None
    text = " · ".join(x for x in (mc, f"{loader[0]} {loader[1]}".strip() if loader else None) if x)
    return text, bool(mc == TARGET_MC and loader and loader[0] == "NeoForge")


def flat_hint(root: Path) -> tuple[str, Optional[bool]]:
    versions = find_child(root, "versions")
    if not versions:
        return "", None
    try:
        names = [v.name for v in versions.iterdir() if v.is_dir()]
    except OSError:
        return "", None
    hit = [n for n in names if n.lower().startswith("neoforge-21.1")]
    return (hit[0], True) if hit else ("sem NeoForge 1.21.1 instalado", False)


def resolve_mods_dir(inst: Path) -> Path:
    for sub in ("minecraft", ".minecraft", ""):
        base = inst / sub if sub else inst
        if base.is_dir():
            mods = find_child(base, "mods")
            if mods:
                return mods
    for sub in ("minecraft", ".minecraft"):
        if (inst / sub).is_dir():
            return inst / sub / "mods"
    return inst / "mods"


def flat_mods_dir(root: Path) -> Path:
    return find_child(root, "mods") or (root / "mods")


# ───────────────────────────── instalação ────────────────────────────────
def install_pack(pack: RemotePack, mods_dir: Path) -> dict:
    if not pack.resolved:
        with Spinner("Listando os mods do repositório…"):
            load_repo_mods(pack)
    if not (pack.direct or pack.extras):
        raise FriendlyError("Não há nada para instalar: sem mods no repositório e sem link no version.txt.")

    mods_dir.mkdir(parents=True, exist_ok=True)
    mf = load_manifest(mods_dir) or {}
    old_files: dict = dict(mf.get("files", {}))
    old_arch: dict = dict(mf.get("archives", {}))
    new_files: dict = {}
    new_arch: dict = {}
    kept = 0

    todo_direct: list[RemoteFile] = []
    for f in pack.direct:
        if (mods_dir / f.name).exists() and old_files.get(f.name) == f.fp:
            new_files[f.name] = f.fp
            kept += 1
        else:
            todo_direct.append(f)
    todo_extras: list[RemoteFile] = []
    for z in pack.extras:
        rec = old_arch.get(z.name)
        if rec and rec.get("fp") == z.fp and all((mods_dir / n).exists() for n in rec.get("files", [])):
            new_arch[z.name] = rec
            for n in rec["files"]:
                new_files[n] = z.fp
                kept += 1
        else:
            todo_extras.append(z)

    prog = Progress(len(todo_direct) + len(todo_extras))
    installed = 0
    try:
        for f in todo_direct:
            prog.begin(f.name)
            fetch_to_file(f, mods_dir / f.name, prog.tick)
            new_files[f.name] = f.fp
            installed += 1
            prog.end_item()
        for z in todo_extras:
            prog.begin("baixando do Google Drive…" if drive_id(z.url) else z.name)
            tmp = Path(tempfile.gettempdir()) / f"{APP_NAME}-{os.getpid()}-{z.name}.tmp"
            try:
                fname = fetch_extra(z, tmp, prog.tick)
                if fname:
                    prog.name = fname
                names = place_download(tmp, fname, mods_dir)
            finally:
                try:
                    tmp.unlink()
                except OSError:
                    pass
            for n in names:
                new_files[n] = z.fp
            new_arch[z.name] = {"fp": z.fp, "files": names}
            installed += len(names)
            prog.end_item()
    except BaseException:
        prog.close()
        # guarda o que já foi feito; pack_fp antigo mantém a instalação marcada como desatualizada
        save_manifest(mods_dir, {**mf, "files": {**old_files, **new_files}, "archives": {**old_arch, **new_arch}})
        raise
    prog.close()

    removed = []
    for name in old_files:
        if name not in new_files:
            try:
                (mods_dir / name).unlink()
                removed.append(name)
            except OSError:
                pass

    save_manifest(
        mods_dir,
        {
            "repo": REPO,
            "version": pack.label,
            "pack_fp": pack.fp,
            "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "files": new_files,
            "archives": new_arch,
        },
    )
    return {"installed": installed, "kept": kept, "removed": removed}


# ───────────────────────────── fluxos da UI ──────────────────────────────
def manual_target() -> Optional[tuple[str, Optional[str], Path]]:
    raw = ask("Cole o caminho da pasta do launcher (ou da pasta mods) — vazio para voltar")
    if not raw:
        return None
    p = Path(os.path.expandvars(os.path.expanduser(raw)))
    if not p.exists():
        warn("Essa pasta não existe.")
        return None
    mods = p if p.name.lower() == "mods" else resolve_mods_dir(p) if looks_like_instance(p) else flat_mods_dir(p)
    return "Pasta manual", None, mods


def choose_target() -> Optional[tuple[str, Optional[str], Path]]:
    with Spinner("Procurando launchers instalados…"):
        launchers = detect_launchers()
    opts: list[Opt] = []
    for l in launchers:
        if l.instances:
            badge, color = (f"{l.n_instances} instância(s)", VIOLET)
            hint = pretty_path(l.root)
        else:
            _, good = flat_hint(l.root)
            badge, color = ("NeoForge ✔", GREEN) if good else ("", GRAY)
            hint = pretty_path(l.root)
        opts.append(Opt(l.name, hint, badge, color, l))
    opts.append(Opt("Escolher pasta manualmente…", "caso o seu launcher não apareça", value="manual"))

    while True:
        i = select("Qual launcher você usa?", opts, f"{len(launchers)} encontrado(s)")
        if i is None:
            return None
        val = opts[i].value
        if val == "manual":
            r = manual_target()
            if r:
                return r
            continue
        lau: Launcher = val  # type: ignore[assignment]
        if not lau.instances:
            return lau.name, None, flat_mods_dir(lau.root)

        iopts: list[Opt] = []
        for inst in list_instances(lau.instances):
            text, good = describe_instance(inst)
            badge, color = ("compatível ✔", GREEN) if good else (("outra versão", YELLOW) if good is False else ("", GRAY))
            iopts.append(Opt(inst.name, text, badge, color, inst))
        if find_child(lau.root, "mods"):
            iopts.append(Opt("Pasta raiz do launcher", "mods direto no launcher", value="root"))
        if not iopts:
            warn(f"O {lau.name} não tem nenhuma instância ainda.")
            continue
        j = select(f"Qual instância do {lau.name}?", iopts, f"{len(iopts)} encontrada(s)")
        if j is None:
            continue
        if iopts[j].value == "root":
            return lau.name, None, flat_mods_dir(lau.root)
        inst_path: Path = iopts[j].value  # type: ignore[assignment]
        return lau.name, inst_path.name, resolve_mods_dir(inst_path)


def do_install(pack: RemotePack, launcher: str, instance: Optional[str], mods_dir: Path) -> bool:
    print()
    try:
        res = install_pack(pack, mods_dir)
    except FriendlyError as e:
        fail(str(e))
        return False
    except OSError as e:
        fail(f"Não consegui escrever em {pretty_path(mods_dir)}: {e}")
        return False
    remember_install(launcher, instance, mods_dir)
    lines = [
        paint("Tudo pronto! ♥", GREEN, True),
        "",
        f"{dim('Destino ')} {pretty_path(mods_dir)}",
        f"{dim('Versão  ')} {pack.label}",
        f"{dim('Novos   ')} {res['installed']}   {dim('já em dia')} {res['kept']}   {dim('removidos')} {len(res['removed'])}",
        "",
        dim("Abra o launcher e jogue. Rode o installer de novo pra atualizar."),
    ]
    panel(lines, GREEN)
    return True


def install_flow(pack: RemotePack) -> bool:
    target = choose_target()
    if not target:
        return False
    launcher, instance, mods_dir = target
    print()
    panel(
        [
            paint("Resumo", WHITE, True),
            f"{dim('Launcher ')} {launcher}",
            f"{dim('Instância')} {instance or '—'}",
            f"{dim('Destino  ')} {pretty_path(mods_dir)}",
            f"{dim('Modpack  ')} {pack.label} · {pack.count_label}",
        ]
    )
    print()
    i = select("Instalar agora?", [Opt("Sim, instalar"), Opt("Não, voltar")])
    if i != 0:
        return False
    return do_install(pack, launcher, instance, mods_dir)


def show_statuses(pack: RemotePack, installs: list[dict]) -> list[dict]:
    outdated = []
    info("Verificando atualizações das suas instalações")
    for inst in installs:
        st, ver = install_status(inst, pack)
        title = clip(inst_title(inst), 38)
        if st == "ok":
            print(f"    {paint('✔', GREEN)} {title:<38} {dim('atualizado · ' + ver)}")
        elif st == "outdated":
            outdated.append(inst)
            print(f"    {paint('⬆', YELLOW, True)} {title:<38} {paint(f'{ver} → {pack.label}', YELLOW)}")
        else:
            print(f"    {paint('✖', GRAY)} {title:<38} {dim('pasta/manifest não encontrado')}")
    print()
    return outdated


def pause() -> None:
    if TTY and (IS_WIN or getattr(sys, "frozen", False)):
        try:
            input(dim("  Pressione Enter para sair…"))
        except EOFError:
            pass


def main() -> int:
    ap = argparse.ArgumentParser(description="Installer do modpack bemylover (NeoForge 1.21.1)")
    ap.add_argument("--check", action="store_true", help="só verifica atualizações (exit 10 se houver)")
    ap.add_argument("--update", action="store_true", help="atualiza tudo que já foi instalado, sem perguntas")
    args = ap.parse_args()

    banner()
    try:
        with Spinner("Consultando o GitHub…"):
            pack = fetch_pack()
    except FriendlyError as e:
        fail(str(e).replace("\n", "\n    "))
        pause()
        return 2
    ok(f"Versão {paint(pack.label, WHITE, True)} do modpack · {pack.count_label}")
    print()

    installs = load_installs()
    outdated = show_statuses(pack, installs) if installs else []

    if args.check:
        return 10 if outdated else 0
    if args.update:
        for inst in outdated:
            info(f"Atualizando {inst_title(inst)}")
            do_install(pack, inst["launcher"], inst.get("instance"), Path(inst["mods_dir"]))
        return 0

    while True:
        opts: list[Opt] = []
        if outdated:
            opts.append(Opt(f"Atualizar {len(outdated)} instalação(ões) desatualizada(s)", badge="novo ⬆", badge_color=YELLOW, value="update"))
        opts.append(Opt("Instalar em um launcher / instância", value="install"))
        opts.append(Opt("Sair", value="exit"))
        if not installs and len(opts) == 2:
            choice = "install"
        else:
            i = select("O que você quer fazer?", opts, back=False)
            choice = opts[i].value if i is not None else "exit"

        if choice == "exit":
            return 0
        if choice == "update":
            for inst in outdated:
                info(f"Atualizando {inst_title(inst)}")
                do_install(pack, inst["launcher"], inst.get("instance"), Path(inst["mods_dir"]))
            pause()
            return 0
        if install_flow(pack):
            pause()
            return 0
        installs = load_installs() or installs  # voltou: mostra o menu normal
        installs = installs or [{}]


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        show_cursor()
        print(f"\n  {dim('Cancelado.')}")
        sys.exit(130)
