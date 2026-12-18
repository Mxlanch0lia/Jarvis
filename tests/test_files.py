"""Файловые инструменты: доступ только к своим путям, «да» на опасное, корзина-подделка."""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from jarvis.actions import files
from jarvis.core import CONFIRM, SAFE, Call, Registry, Result

KNOWN_KEYS = ("desktop", "downloads", "documents", "pictures", "videos", "music")


class Confirm:
    def __init__(self) -> None:
        self.answer = False
        self.asked: list[tuple[str, str]] = []
        self.during: Callable[[], None] | None = None

    def __call__(self, tool: Any, args: dict[str, Any], question: str = "", details: str = "", trust: str = "") -> bool:
        self.asked.append((question, details))
        if self.during is not None:
            self.during()
        return self.answer


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    home = tmp_path / "home"
    home.mkdir()
    projects = tmp_path / "Projects"
    projects.mkdir()
    known = {
        "desktop": home / "Desktop",
        "downloads": home / "Downloads",
        "documents": home / "Documents",
        "pictures": home / "Pictures",
        "videos": home / "Videos",
        "music": home / "Music",
    }
    for path in known.values():
        path.mkdir()
    monkeypatch.setattr(files, "_projects_root", lambda: projects)

    def fake_known(name: str) -> Path:
        if name in known:
            return known[name]
        raise KeyError(name)

    monkeypatch.setattr(files._windows, "_known_folder_path", fake_known)
    return SimpleNamespace(home=home.resolve(), projects=projects.resolve(), known=known, tmp=tmp_path.resolve())


def registry(env: SimpleNamespace) -> tuple[Registry, Confirm]:
    confirm = Confirm()
    reg = Registry(confirm)
    for tool in files.tools(env.home):
        reg.add(tool)
    return reg, confirm


def call(reg: Registry, name: str, **args: Any) -> Result:
    return reg.run(Call(name, args))


def test_tools_contract(env: SimpleNamespace) -> None:
    tools = {tool.name: tool for tool in files.tools(env.home)}
    assert set(tools) == {
        "list_folder", "find_files", "read_file", "write_file", "open_file",
        "make_folder", "move_file", "copy_file", "delete_file", "move_files", "delete_files",
    }
    for tool in tools.values():
        assert tool.description.strip()
        assert tool.parameters["type"] == "object"
        for prop in tool.parameters["properties"].values():
            assert prop.get("description")
    for name in ("write_file", "open_file", "move_file", "delete_file"):
        assert tools[name].risk == CONFIRM
        assert tools[name].two_step is True
    for name in ("list_folder", "find_files", "read_file", "make_folder", "copy_file"):
        assert tools[name].risk == SAFE
    assert tools["write_file"].parameters["required"] == ["path", "text"]
    assert set(tools["move_file"].parameters["required"]) == {"src", "dst"}


def test_list_folder_sorts_hides_and_formats(env: SimpleNamespace) -> None:
    reg, confirm = registry(env)
    home = env.home
    (home / "Папка").mkdir()
    (home / "b.txt").write_text("bb", encoding="utf-8")
    (home / "a.txt").write_text("a", encoding="utf-8")
    (home / ".ssh").mkdir()
    (home / ".env").write_text("SECRET=1", encoding="utf-8")
    (home / "AppData").mkdir()
    (home / "key.pem").write_text("x", encoding="utf-8")
    (home / "x.kdbx").write_text("x", encoding="utf-8")
    (home / "id_rsa").write_text("x", encoding="utf-8")
    (home / "Cookies").write_text("x", encoding="utf-8")
    (home / "Login Data").write_text("x", encoding="utf-8")
    (home / "vault.txt").write_text("можно читать", encoding="utf-8")

    result = call(reg, "list_folder", path=str(home))
    assert result.ok
    lines = result.speech.splitlines()
    body = lines[1:]
    folder_lines = [line for line in body if "— папка," in line]
    assert len(folder_lines) == 7
    assert body[:7] == folder_lines
    assert any("Папка — папка" in line for line in folder_lines)
    assert body[7].startswith("8. a.txt")
    assert body[8].startswith("9. b.txt")
    assert len(body) == 10
    assert not any(line[3:].startswith(("AppData", ".env", ".ssh", "key.pem", "x.kdbx", "id_rsa", "Cookies", "Login Data")) for line in body)
    assert any("vault.txt" in line for line in body)
    assert "Б," in result.speech or "Б —" in result.speech
    assert confirm.asked == []


def test_list_folder_limit_and_aliases(env: SimpleNamespace) -> None:
    reg, _ = registry(env)
    many = env.home / "many"
    many.mkdir()
    for index in range(105):
        (many / f"f{index:03d}.txt").write_text("x", encoding="utf-8")
    result = call(reg, "list_folder", path=str(many))
    assert result.ok
    assert "Список обрезан" in result.speech
    assert "100 из 105" in result.speech
    numbered = [line for line in result.speech.splitlines() if line[:1].isdigit() and ". " in line[:5]]
    assert len(numbered) == 100
    assert numbered[-1].startswith("100. ")

    docs = env.known["documents"]
    (docs / "doc.txt").write_text("документ", encoding="utf-8")
    result = call(reg, "list_folder", path="Документы")
    assert result.ok
    assert "doc.txt" in result.speech
    result = call(reg, "read_file", path=str(Path("Документы") / "doc.txt"))
    assert result.ok and "документ" in result.speech
    assert call(reg, "list_folder", path="Загрузки").ok
    assert call(reg, "list_folder", path="Desktop").ok


def test_list_folder_errors_and_outside(env: SimpleNamespace) -> None:
    reg, _ = registry(env)
    (env.home / "file.txt").write_text("x", encoding="utf-8")
    outside = env.tmp / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    assert not call(reg, "list_folder", path=str(env.home / "file.txt")).ok
    assert not call(reg, "list_folder", path=str(env.home / "missing")).ok
    assert not call(reg, "list_folder", path=str(outside.parent)).ok
    assert not call(reg, "list_folder", path=r"C:\Windows").ok
    assert not call(reg, "read_file", path=str(outside)).ok
    assert not call(reg, "read_file", path=str(Path("..") / "outside.txt")).ok
    assert not call(reg, "read_file", path=str(env.home / ".." / "outside.txt")).ok
    # Абсолютный путь внутри C:\Projects (подменённого) разрешён.
    (env.projects / "notes.txt").write_text("заметка", encoding="utf-8")
    result = call(reg, "read_file", path=str(env.projects / "notes.txt"))
    assert result.ok and "заметка" in result.speech


def test_junction_outside_is_denied(env: SimpleNamespace) -> None:
    reg, _ = registry(env)
    outside = env.tmp / "outside_dir"
    outside.mkdir()
    (outside / "secret.txt").write_text("чужое", encoding="utf-8")
    link = env.home / "link"
    try:
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))
    except Exception:
        pytest.skip("не удалось создать junction")
    result = call(reg, "list_folder", path=str(env.home))
    assert result.ok
    assert "link" not in result.speech
    assert not call(reg, "read_file", path=str(link / "secret.txt")).ok
    assert not call(reg, "read_file", path="link/secret.txt").ok
    result = call(reg, "find_files", query="secret")
    assert result.ok and "чужое" not in result.speech and "secret.txt" not in result.speech


def test_read_file_encodings_binary_and_limits(env: SimpleNamespace) -> None:
    reg, _ = registry(env)
    home = env.home
    (home / "utf8.txt").write_text("Привет, мир", encoding="utf-8")
    (home / "bom.txt").write_bytes("Привет".encode("utf-8-sig"))
    (home / "cp1251.txt").write_bytes("Привет из cp1251".encode("cp1251"))
    (home / "binary.bin").write_bytes(b"\x00\x01\x02\x03")
    (home / "doc.docx").write_text("на самом деле текст", encoding="utf-8")
    (home / "doc.pdf").write_text("%PDF-1.4", encoding="utf-8")
    (home / "long.txt").write_text("a" * 20001, encoding="utf-8")

    assert "Привет, мир" in call(reg, "read_file", path=str(home / "utf8.txt")).speech
    assert "Привет" in call(reg, "read_file", path=str(home / "bom.txt")).speech
    assert "Привет из cp1251" in call(reg, "read_file", path=str(home / "cp1251.txt")).speech
    binary = call(reg, "read_file", path=str(home / "binary.bin"))
    assert not binary.ok and "двоичн" in binary.speech.lower()
    docx = call(reg, "read_file", path=str(home / "doc.docx"))
    assert not docx.ok and "Word" in docx.speech
    pdf = call(reg, "read_file", path=str(home / "doc.pdf"))
    assert not pdf.ok and "PDF" in pdf.speech
    long_result = call(reg, "read_file", path=str(home / "long.txt"))
    assert long_result.ok
    assert "a" * 20000 in long_result.speech
    assert "a" * 20001 not in long_result.speech
    assert "Текст обрезан" in long_result.speech
    assert not call(reg, "read_file", path=str(home / "nope.txt")).ok
    assert not call(reg, "read_file", path=str(home)).ok


def test_jarvis_files_rules(env: SimpleNamespace) -> None:
    reg, confirm = registry(env)
    jarvis_dir = env.projects / "Jarvis"
    code_dir = jarvis_dir / "jarvis"
    code_dir.mkdir(parents=True)
    (code_dir / "app.py").write_text("print_code = 1", encoding="utf-8")
    (jarvis_dir / "settings.json").write_text('{"secret": "token"}', encoding="utf-8")
    (jarvis_dir / "prefs.json").write_text("{}", encoding="utf-8")
    (jarvis_dir / "config.toml").write_text("key = 1", encoding="utf-8")

    # Код читать можно, но не изменять.
    result = call(reg, "read_file", path=str(code_dir / "app.py"))
    assert result.ok and "print_code" in result.speech
    for path in (code_dir / "app.py", code_dir / "new.py"):
        result = call(reg, "write_file", path=str(path), text="x")
        assert not result.ok and "только для чтения" in result.speech
    assert not call(reg, "delete_file", path=str(code_dir / "app.py")).ok
    assert not call(reg, "move_file", src=str(code_dir / "app.py"), dst=str(env.home / "app.py")).ok
    assert not call(reg, "copy_file", src=str(env.home / "x.txt"), dst=str(code_dir / "x.txt")).ok
    assert confirm.asked == []

    # Настройки Jarvis закрыты и не видны в списке.
    for name in ("settings.json", "prefs.json", "config.toml"):
        path = jarvis_dir / name
        result = call(reg, "read_file", path=str(path))
        assert not result.ok
        assert "token" not in result.speech
        assert not call(reg, "write_file", path=str(path), text="x").ok
        assert not call(reg, "delete_file", path=str(path)).ok
    listing = call(reg, "list_folder", path=str(jarvis_dir))
    assert listing.ok
    for name in ("settings.json", "prefs.json", "config.toml"):
        assert name not in listing.speech
    assert "jarvis" in listing.speech
    assert confirm.asked == []


def test_forbidden_names_and_paths(env: SimpleNamespace) -> None:
    reg, confirm = registry(env)
    (env.home / ".ssh").mkdir()
    (env.home / "AppData").mkdir()
    for path in (
        env.home / ".ssh" / "config",
        env.home / ".env",
        env.home / "AppData" / "x.txt",
        env.home / "id_rsa.pub",
        env.home / "Cookies",
        env.home / "Login Data",
        env.home / "private.pem",
        env.home / "private.key",
        env.home / "pass.kdbx",
        env.tmp / "outside.txt",
    ):
        result = call(reg, "write_file", path=str(path), text="x")
        assert not result.ok, path
    assert not call(reg, "make_folder", path=str(env.home / ".hidden")).ok
    assert not (env.home / ".hidden").exists()
    assert confirm.asked == []


def test_find_files_words_skips_and_order(env: SimpleNamespace) -> None:
    reg, _ = registry(env)
    home = env.home
    work = home / "Работа"
    (work / "node_modules").mkdir(parents=True)
    (work / "Sub").mkdir()
    (home / ".venv").mkdir()
    (home / ".secret").mkdir()
    pdf = work / "Отчёт 2026.PDF"
    pdf.write_text("x", encoding="utf-8")
    other = work / "список.txt"
    other.write_text("x", encoding="utf-8")
    (work / "node_modules" / "findme.txt").write_text("x", encoding="utf-8")
    (home / ".venv" / "findme.txt").write_text("x", encoding="utf-8")
    (home / ".secret" / "findme.txt").write_text("x", encoding="utf-8")

    result = call(reg, "find_files", query="отчет pdf")
    assert result.ok
    assert "Отчёт 2026.PDF" in result.speech
    assert "список.txt" not in result.speech
    result = call(reg, "find_files", query="ОТЧЁТ")
    assert result.ok and "Отчёт 2026.PDF" in result.speech
    result = call(reg, "find_files", query="findme")
    assert result.ok and "Ничего не нашёл" in result.speech

    old = work / "note_old.txt"
    new = work / "note_new.txt"
    old.write_text("old", encoding="utf-8")
    new.write_text("new", encoding="utf-8")
    now = time.time()
    os.utime(old, (now - 5000, now - 5000))
    os.utime(new, (now - 10, now - 10))
    result = call(reg, "find_files", query="note txt", folder=str(work))
    assert result.ok
    lines = result.speech.splitlines()
    assert "note_new.txt" in lines[3] and "note_old.txt" in lines[4]

    old2 = work / "age_old.log"
    new2 = work / "age_new.log"
    old2.write_text("x", encoding="utf-8")
    new2.write_text("x", encoding="utf-8")
    os.utime(old2, (now - 10 * 86400, now - 10 * 86400))
    os.utime(new2, (now - 60, now - 60))
    result = call(reg, "find_files", query="age log", folder=str(work), newer_than_days=2)
    assert "age_new.log" in result.speech
    assert "age_old.log" not in result.speech

    assert not call(reg, "find_files", query="   ").ok
    assert not call(reg, "find_files", query="x", folder=str(env.tmp / "missing")).ok
    assert not call(reg, "find_files", query="x", folder=str(env.tmp)).ok


def test_find_files_limit_and_5_seconds(env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    reg, _ = registry(env)
    bulk = env.home / "bulk"
    bulk.mkdir()
    base = time.time() - 1000
    for index in range(65):
        path = bulk / f"item_{index:02d}.txt"
        path.write_text("x", encoding="utf-8")
        stamp = base + index
        os.utime(path, (stamp, stamp))
    result = call(reg, "find_files", query="item txt")
    assert result.ok
    assert "Список обрезан" in result.speech
    assert "показаны 60" in result.speech
    # Самые новые первыми: item_64 на первом месте, item_05 последний из показанных.
    body = result.speech.splitlines()
    assert "item_64.txt" in body[3]
    assert "item_05.txt" in body[62]
    assert "item_04.txt" not in result.speech

    values = iter([0.0, 0.0, 100.0, 100.0])
    monkeypatch.setattr(files.time, "monotonic", lambda: next(values, 100.0))
    result = call(reg, "find_files", query="item txt")
    assert result.ok
    assert "5 секунд" in result.speech


def test_write_file_new_and_existing(env: SimpleNamespace) -> None:
    reg, confirm = registry(env)
    home = env.home
    new_path = home / "new.txt"
    result = call(reg, "write_file", path=str(new_path), text="привет")
    assert result.ok
    assert new_path.read_text(encoding="utf-8") == "привет"
    assert confirm.asked == []
    assert not any(name.startswith(".jarvis-") for name in os.listdir(home))

    target = home / "edit.txt"
    target.write_text("old", encoding="utf-8")
    confirm.answer = False
    result = call(reg, "write_file", path=str(target), text="новый текст")
    assert result == Result(False, "Отменил.")
    assert target.read_text(encoding="utf-8") == "old"
    assert len(confirm.asked) == 1
    question, details = confirm.asked[0]
    assert question == f"Изменить файл {target.resolve()}?"
    assert "3 байт" in details and f"{len('новый текст'.encode('utf-8'))} байт" in details

    confirm.answer = True
    result = call(reg, "write_file", path=str(target), text="новый текст")
    assert result.ok
    assert target.read_text(encoding="utf-8") == "новый текст"
    assert target.name in result.speech

    # Дописывание.
    confirm.asked.clear()
    result = call(reg, "write_file", path=str(target), text="!", append=True)
    assert result.ok
    assert target.read_text(encoding="utf-8") == "новый текст!"
    assert "21 байт" in confirm.asked[0][1] and "22 байт" in confirm.asked[0][1]

    assert not call(reg, "write_file", path=str(home / "no_dir" / "x.txt"), text="x").ok
    assert not call(reg, "write_file", path=str(home), text="x").ok


def test_write_file_changed_before_commit(env: SimpleNamespace) -> None:
    reg, confirm = registry(env)
    target = env.home / "doc.txt"
    target.write_text("old", encoding="utf-8")
    confirm.answer = True

    def change() -> None:
        target.write_text("changed elsewhere", encoding="utf-8")

    confirm.during = change
    result = call(reg, "write_file", path=str(target), text="my new text")
    assert not result.ok
    assert "изменился" in result.speech
    assert target.read_text(encoding="utf-8") == "changed elsewhere"


def test_write_file_executable_always_asks(env: SimpleNamespace) -> None:
    reg, confirm = registry(env)
    script = env.home / "run.bat"
    confirm.answer = False
    result = call(reg, "write_file", path=str(script), text="echo hi")
    assert result == Result(False, "Отменил.")
    assert not script.exists()
    assert len(confirm.asked) == 1
    assert "исполняемый файл" in confirm.asked[0][0] and str(script.resolve()) in confirm.asked[0][0]

    confirm.answer = True
    result = call(reg, "write_file", path=str(script), text="echo hi")
    assert result.ok and script.read_text(encoding="utf-8") == "echo hi"

    confirm.asked.clear()
    confirm.answer = False
    result = call(reg, "write_file", path=str(script), text="echo bye")
    assert result == Result(False, "Отменил.")
    assert confirm.asked[0][0] == f"Изменить файл {script.resolve()}?"
    assert script.read_text(encoding="utf-8") == "echo hi"

    # Новый исполняемый файл, появившийся до commit, не перезаписываем.
    exe = env.home / "tool.cmd"
    confirm.answer = True
    confirm.asked.clear()
    confirm.during = lambda: exe.write_text("someone else", encoding="utf-8")
    result = call(reg, "write_file", path=str(exe), text="mine")
    assert not result.ok
    assert exe.read_text(encoding="utf-8") == "someone else"


def test_open_file_and_executables(env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    reg, confirm = registry(env)
    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", lambda path, *a, **k: opened.append(str(path)))
    doc = env.home / "doc.txt"
    doc.write_text("text", encoding="utf-8")
    result = call(reg, "open_file", path=str(doc))
    assert result.ok
    assert opened == [str(doc.resolve())]
    assert confirm.asked == []

    opened.clear()
    script = env.home / "run.ps1"
    script.write_text("Write-Output 1", encoding="utf-8")
    confirm.answer = False
    result = call(reg, "open_file", path=str(script))
    assert result == Result(False, "Отменил.")
    assert opened == []
    assert confirm.asked[0][0] == f"Запустить файл {script.resolve()}?"

    confirm.answer = True
    confirm.during = lambda: script.write_text("Write-Output changed!", encoding="utf-8")
    result = call(reg, "open_file", path=str(script))
    assert not result.ok and "изменился" in result.speech
    assert opened == []

    confirm.during = None
    result = call(reg, "open_file", path=str(script))
    assert result.ok
    assert opened == [str(script.resolve())]
    assert not call(reg, "open_file", path=str(env.home / "missing.txt")).ok
    assert not call(reg, "open_file", path=str(env.home)).ok
    assert not call(reg, "open_file", path=str(env.home / ".env")).ok


def test_make_folder(env: SimpleNamespace) -> None:
    reg, confirm = registry(env)
    target = env.home / "Новая" / "Вложенная"
    result = call(reg, "make_folder", path=str(target))
    assert result.ok and target.is_dir()
    assert confirm.asked == []
    again = call(reg, "make_folder", path=str(target))
    assert again.ok and "уже существует" in again.speech
    file_path = env.home / "file.txt"
    file_path.write_text("x", encoding="utf-8")
    assert not call(reg, "make_folder", path=str(file_path)).ok


def test_move_file_rename_confirmed_and_rechecks(env: SimpleNamespace) -> None:
    reg, confirm = registry(env)
    home = env.home
    src = home / "a.txt"
    src.write_text("a", encoding="utf-8")
    # Переименование в той же папке — сразу, без вопроса.
    result = call(reg, "move_file", src=str(src), dst=str(home / "b.txt"))
    assert result.ok and confirm.asked == []
    assert not src.exists() and (home / "b.txt").exists()

    # Один файл в другую свою папку: легко вернуть, поэтому без вопроса.
    src2 = home / "b.txt"
    dst2 = env.known["documents"] / "b.txt"
    result = call(reg, "move_file", src=str(src2), dst=str(dst2))
    assert result.ok and dst2.exists() and not src2.exists() and confirm.asked == []

    # Не перезаписываем существующий файл, вопрос не задаётся.
    confirm.asked.clear()
    (home / "one.txt").write_text("1", encoding="utf-8")
    (env.known["documents"] / "two.txt").write_text("keep", encoding="utf-8")
    result = call(reg, "move_file", src=str(home / "one.txt"), dst=str(env.known["documents"] / "two.txt"))
    assert not result.ok
    assert (env.known["documents"] / "two.txt").read_text(encoding="utf-8") == "keep"
    assert (home / "one.txt").exists()
    assert confirm.asked == []

    confirm.answer = True
    # Папка в другую папку.
    confirm.during = None
    folder = home / "Папка1"
    folder.mkdir()
    (folder / "in.txt").write_text("x", encoding="utf-8")
    result = call(reg, "move_file", src=str(folder), dst=str(env.known["documents"] / "Папка1"))
    assert result.ok
    assert (env.known["documents"] / "Папка1" / "in.txt").exists()
    assert "Переместить папку" in confirm.asked[-1][0]

    assert not call(reg, "move_file", src=str(home / "missing"), dst=str(home / "x")).ok
    assert not call(reg, "move_file", src=str(home), dst=str(home / "inside")).ok
    assert not call(reg, "move_file", src=str(dst2), dst=str(env.projects / "Jarvis" / "jarvis" / "x.txt")).ok


def test_copy_file_no_overwrite_and_rules(env: SimpleNamespace) -> None:
    reg, confirm = registry(env)
    home = env.home
    src = home / "src.txt"
    src.write_text("данные", encoding="utf-8")
    dst = home / "copy.txt"
    result = call(reg, "copy_file", src=str(src), dst=str(dst))
    assert result.ok and confirm.asked == []
    assert dst.read_text(encoding="utf-8") == "данные" and src.exists()

    dst.write_text("не трогать", encoding="utf-8")
    other = home / "other.txt"
    other.write_text("новое", encoding="utf-8")
    result = call(reg, "copy_file", src=str(other), dst=str(dst))
    assert not result.ok
    assert dst.read_text(encoding="utf-8") == "не трогать"

    folder = home / "folder"
    folder.mkdir()
    assert not call(reg, "copy_file", src=str(folder), dst=str(home / "folder2")).ok
    assert not call(reg, "copy_file", src=str(home / "missing"), dst=str(home / "m")).ok

    # Из кода Jarvis читать и копировать можно, обратно — нельзя.
    code = env.projects / "Jarvis" / "jarvis"
    code.mkdir(parents=True)
    (code / "mod.py").write_text("value = 1", encoding="utf-8")
    result = call(reg, "copy_file", src=str(code / "mod.py"), dst=str(home / "mod.py"))
    assert result.ok and (home / "mod.py").exists()
    assert not call(reg, "copy_file", src=str(home / "mod.py"), dst=str(code / "mod2.py")).ok


def test_delete_file_confirm_details_and_recheck(
    env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg, confirm = registry(env)
    trashed: list[str] = []
    monkeypatch.setattr(files, "send2trash", lambda path: trashed.append(str(path)))
    home = env.home

    target = home / "del.txt"
    target.write_text("удали меня", encoding="utf-8")
    confirm.answer = False
    result = call(reg, "delete_file", path=str(target))
    assert result == Result(False, "Отменил.")
    assert trashed == [] and target.exists()
    assert confirm.asked[0][0] == f"Удалить в корзину {target.resolve()}?"
    assert "байт" in confirm.asked[0][1]

    confirm.answer = True
    result = call(reg, "delete_file", path=str(target))
    assert result.ok and trashed == [str(target.resolve())]

    # Папка: details с числом файлов (рекурсивно).
    folder = home / "Папка"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.txt").write_text("1", encoding="utf-8")
    (folder / "sub" / "b.txt").write_text("2", encoding="utf-8")
    (folder / "sub" / "c.txt").write_text("3", encoding="utf-8")
    trashed.clear()
    confirm.asked.clear()
    result = call(reg, "delete_file", path=str(folder))
    assert result.ok
    assert confirm.asked[0][0] == f"Удалить в корзину {folder.resolve()}?"
    assert "3" in confirm.asked[0][1] and "файлов" in confirm.asked[0][1]
    assert trashed == [str(folder.resolve())]

    # Файл изменился между вопросом и «да».
    trashed.clear()
    file2 = home / "changed.txt"
    file2.write_text("old", encoding="utf-8")
    confirm.during = lambda: file2.write_text("changed text", encoding="utf-8")
    result = call(reg, "delete_file", path=str(file2))
    assert not result.ok and "изменился" in result.speech
    assert trashed == []

    # В папке стало больше файлов.
    folder2 = home / "Папка2"
    folder2.mkdir()
    (folder2 / "a.txt").write_text("a", encoding="utf-8")
    confirm.during = lambda: (folder2 / "b.txt").write_text("b", encoding="utf-8")
    result = call(reg, "delete_file", path=str(folder2))
    assert not result.ok
    assert trashed == []


def test_delete_protected_roots(env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    reg, confirm = registry(env)
    trashed: list[str] = []
    monkeypatch.setattr(files, "send2trash", lambda path: trashed.append(str(path)))
    protected = [
        env.home,
        env.known["downloads"],
        env.known["documents"],
        env.projects,
        env.projects / "Jarvis",
        env.projects / "OtherProject",
    ]
    (env.projects / "Jarvis").mkdir()
    (env.projects / "OtherProject" / "sub").mkdir(parents=True)
    for path in protected:
        result = call(reg, "delete_file", path=str(path))
        assert not result.ok, path
        assert "Корневые" in result.speech or "только для чтения" in result.speech
    assert trashed == []
    assert confirm.asked == []

    # Вложенную папку удалить можно (через подтверждение).
    confirm.answer = True
    result = call(reg, "delete_file", path=str(env.projects / "OtherProject" / "sub"))
    assert result.ok and trashed == [str((env.projects / "OtherProject" / "sub").resolve())]
    assert not call(reg, "delete_file", path=str(env.home / "missing.txt")).ok
    assert not call(reg, "delete_file", path=str(env.home / ".ssh")).ok


def test_logs_do_not_contain_names_or_text(env: SimpleNamespace, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="jarvis.actions.files")
    reg, confirm = registry(env)
    secret_name = "секретный_отчёт_42.txt"
    secret_text = "очень секретный текст"
    target = env.home / secret_name
    target.write_text(secret_text, encoding="utf-8")
    call(reg, "list_folder", path=str(env.home))
    call(reg, "read_file", path=str(target))
    call(reg, "find_files", query="секретный")
    confirm.answer = True
    call(reg, "write_file", path=str(target), text="новое содержимое")
    call(reg, "copy_file", src=str(target), dst=str(env.home / "копия_секрет.txt"))
    assert caplog.records
    text = caplog.text
    assert secret_name not in text
    assert secret_text not in text
    assert "новое содержимое" not in text
    assert "секретный" not in text


def test_jarvis_folder_is_read_only(env: SimpleNamespace) -> None:
    """Новый .py рядом с программой выполнился бы при её следующем запуске."""
    (env.projects / "Jarvis").mkdir()
    reg, confirm = registry(env)
    confirm.answer = True
    for name in ("json.py", "note.txt", "Jarvis.cmd"):
        assert not call(reg, "write_file", path=str(env.projects / "Jarvis" / name), text="x").ok
    assert list((env.projects / "Jarvis").iterdir()) == []


def test_many_files_one_question(env: SimpleNamespace) -> None:
    reg, confirm = registry(env)
    target = env.home / "сюда"
    target.mkdir()
    paths = []
    for n in range(25):
        (env.home / f"f{n}.pdf").write_text("x")
        paths.append(str(env.home / f"f{n}.pdf"))
    assert not call(reg, "move_files", paths=paths, folder=str(target)).ok  # ответ «нет»
    assert list(target.iterdir()) == []
    confirm.answer = True
    assert call(reg, "move_files", paths=paths, folder=str(target)).ok
    assert len(list(target.iterdir())) == 25 and len(confirm.asked) == 2


def test_many_files_stop_on_forbidden(env: SimpleNamespace) -> None:
    reg, confirm = registry(env)
    confirm.answer = True
    target = env.home / "t"
    target.mkdir()
    good = env.home / "a.txt"
    good.write_text("x")
    assert not call(reg, "move_files", paths=[str(good), str(env.home / ".ssh" / "id_rsa")], folder=str(target)).ok
    assert good.exists() and confirm.asked == []


def test_move_everything_found_without_listing_paths(env: SimpleNamespace) -> None:
    reg, confirm = registry(env)
    confirm.answer = True
    source, target = env.home / "src", env.home / "src" / "PDF"
    (source / "a").mkdir(parents=True)
    target.mkdir()
    (source / "счёт.pdf").write_text("1")
    (source / "a" / "счёт.pdf").write_text("2")
    (target / "старый.pdf").write_text("3")
    assert not call(reg, "move_files", folder=str(target), found=True).ok  # ещё ничего не искали
    assert call(reg, "find_files", query="pdf", folder=str(source)).ok
    result = call(reg, "move_files", folder=str(target), found=True)
    assert result.ok and "2 из 2" in result.speech and "Уже лежали на месте: 1" in result.speech
    # Одинаковые имена не перезаписаны.
    assert sorted(p.name for p in target.iterdir()) == ["старый.pdf", "счёт (2).pdf", "счёт.pdf"]
    assert sorted((target / n).read_text() for n in ("счёт.pdf", "счёт (2).pdf")) == ["1", "2"]
    assert confirm.asked == []


def test_spoken_russian_finds_latin_names(env: SimpleNamespace) -> None:
    reg, _ = registry(env)
    (env.home / "JarvisTest").mkdir()
    for spoken in ("Джарвис тест", "Джорвиз тест"):
        assert "JarvisTest" in call(reg, "list_folder", path=spoken).speech
    for spoken in ("джарвис тест", "Джорвиз тест"):
        assert "JarvisTest" in call(reg, "find_files", query=spoken).speech
    assert "Похоже" not in call(reg, "list_folder", path="Бухгалтерия").speech


def test_hint_does_not_reveal_closed_names(env: SimpleNamespace) -> None:
    reg, _ = registry(env)
    (env.home / ".sshkeys").mkdir()
    assert ".sshkeys" not in call(reg, "list_folder", path="sshkeys").speech
