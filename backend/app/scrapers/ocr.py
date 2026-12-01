"""Распознавание текста на картинках (каталоги акций, которые магазины публикуют изображениями).

Два движка с одинаковым интерфейсом:
- Tesseract (команда `tesseract`, языки rus и eng) — на серверах GitHub Actions (Ubuntu);
- встроенное распознавание Windows (Windows.Media.Ocr) — для локального запуска на Windows.

Pillow и numpy подключаются только здесь и только когда сбор действительно идёт,
поэтому веб-сервису эти библиотеки не нужны (см. requirements-ocr.txt).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


class OcrUnavailable(Exception):
    pass


@dataclass
class OcrLine:
    text: str
    x: int
    y: int
    w: int
    h: int


def fit_height(image, target: int, pad: int = 12):
    """Обрезает белые поля и масштабирует так, чтобы высота текста была около target пикселей."""
    from PIL import Image, ImageOps
    gray = image.convert("L")
    bbox = ImageOps.invert(gray).getbbox()
    if not bbox:
        return gray
    gray = gray.crop(bbox)
    f = target / max(1, gray.height)
    gray = gray.resize((max(1, round(gray.width * f)), max(1, round(gray.height * f))), Image.LANCZOS)
    canvas = Image.new("L", (gray.width + 2 * pad, gray.height + 2 * pad), 255)
    canvas.paste(gray, (pad, pad))
    return canvas


class OcrEngine(ABC):
    name = ""

    @abstractmethod
    def lines(self, images: list) -> list[list[OcrLine]]:
        """Строки текста (русский и латиница) с координатами — для каждой картинки."""

    @abstractmethod
    def digits(self, images: list) -> list[str]:
        """Одна строка цифр (и знака %) — для каждой картинки."""


class TesseractEngine(OcrEngine):
    name = "Tesseract"

    def __init__(self, cmd: str) -> None:
        self.cmd = cmd

    def _run(self, image, args: list[str]) -> str:
        import io
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        proc = subprocess.run([self.cmd, "stdin", "stdout", *args], input=buf.getvalue(),
                              capture_output=True, timeout=120)
        if proc.returncode != 0:
            raise OcrUnavailable(f"tesseract завершился с ошибкой: {proc.stderr.decode('utf-8', 'replace')[:300]}")
        return proc.stdout.decode("utf-8", "replace")

    def lines(self, images: list) -> list[list[OcrLine]]:
        out = []
        for im in images:
            tsv = self._run(im, ["-l", "rus+eng", "--psm", "6", "tsv"])
            groups: dict[tuple, list[tuple]] = {}
            for row in tsv.splitlines()[1:]:
                p = row.split("\t")
                if len(p) < 12 or p[0] != "5" or not p[11].strip():
                    continue
                key = (int(p[2]), int(p[3]), int(p[4]))  # блок, абзац, строка
                groups.setdefault(key, []).append((int(p[6]), int(p[7]), int(p[8]), int(p[9]), p[11].strip()))
            res = []
            for words in groups.values():
                words.sort()
                x0 = min(w[0] for w in words)
                y0 = min(w[1] for w in words)
                x1 = max(w[0] + w[2] for w in words)
                y1 = max(w[1] + w[3] for w in words)
                res.append(OcrLine(" ".join(w[4] for w in words), x0, y0, x1 - x0, y1 - y0))
            res.sort(key=lambda ln: (ln.y, ln.x))
            out.append(res)
        return out

    def digits(self, images: list) -> list[str]:
        return [self._run(fit_height(im, 48, pad=20), ["--psm", "7", "-c", "tessedit_char_whitelist=0123456789%"]).strip()
                for im in images]


_WIN_SCRIPT = r"""
param([string]$ListFile, [string]$OutFile)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-Op($op, [Type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(-1) | Out-Null; $task.Result }
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('ru'))
if ($null -eq $engine) { throw 'no-ru-ocr' }
$result = @()
foreach ($path in (Get-Content -LiteralPath $ListFile -Encoding UTF8)) {
  if (-not $path) { continue }
  $file = Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
  $stream = Wait-Op ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
  $decoder = Wait-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $bmp = Wait-Op ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
  $res = Wait-Op ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
  $lines = @()
  foreach ($line in $res.Lines) {
    $r = $line.Words | ForEach-Object { $_.BoundingRect }
    $x0 = ($r | ForEach-Object { $_.X } | Measure-Object -Minimum).Minimum
    $y0 = ($r | ForEach-Object { $_.Y } | Measure-Object -Minimum).Minimum
    $x1 = ($r | ForEach-Object { $_.X + $_.Width } | Measure-Object -Maximum).Maximum
    $y1 = ($r | ForEach-Object { $_.Y + $_.Height } | Measure-Object -Maximum).Maximum
    $lines += ,@{ t = $line.Text; x = [int]$x0; y = [int]$y0; w = [int]($x1 - $x0); h = [int]($y1 - $y0) }
  }
  $stream.Dispose()
  $result += ,@{ lines = $lines }
}
ConvertTo-Json -InputObject $result -Depth 5 -Compress | Out-File -LiteralPath $OutFile -Encoding utf8
"""


class WindowsOcrEngine(OcrEngine):
    """Встроенное распознавание Windows 10/11 (нужен установленный русский язык распознавания)."""
    name = "Windows OCR"

    def _batch(self, images: list) -> list[list[OcrLine]]:
        if not images:
            return []
        with tempfile.TemporaryDirectory(prefix="ocr_") as tmp:
            tmpd = Path(tmp)
            paths = []
            for i, im in enumerate(images):
                p = tmpd / f"{i:04d}.png"
                im.save(p, format="PNG")
                paths.append(str(p))
            (tmpd / "list.txt").write_text("\n".join(paths), encoding="utf-8")
            (tmpd / "ocr.ps1").write_text(_WIN_SCRIPT, encoding="utf-8-sig")
            out = tmpd / "out.json"
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(tmpd / "ocr.ps1"), str(tmpd / "list.txt"), str(out)],
                capture_output=True, timeout=600)
            if proc.returncode != 0 or not out.exists():
                raise OcrUnavailable("Windows OCR: " + proc.stderr.decode("cp866", "replace")[:300])
            data = json.loads(out.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            data = [data]
        res = []
        for item in data:
            lines = item.get("lines") or []
            if isinstance(lines, dict):
                lines = [lines]
            res.append([OcrLine(str(ln.get("t") or ""), int(ln["x"]), int(ln["y"]), int(ln["w"]), int(ln["h"]))
                        for ln in lines])
        if len(res) != len(images):
            raise OcrUnavailable(f"Windows OCR вернул {len(res)} результатов вместо {len(images)}")
        return res

    def lines(self, images: list) -> list[list[OcrLine]]:
        return self._batch(images)

    def digits(self, images: list) -> list[str]:
        # Маленькие картинки по одной Windows читает плохо, поэтому они склеиваются
        # в один столбец с большими промежутками, а строки раскладываются обратно по высоте.
        if not images:
            return []
        from PIL import Image
        images = [fit_height(im, 28) for im in images]  # крупные цифры Windows читает хуже
        gap, margin = 40, 40
        width = max(im.width for im in images) + 2 * margin
        height = sum(im.height for im in images) + gap * (len(images) - 1) + 2 * margin
        sheet = Image.new("L", (width, height), 255)
        spans, y = [], margin
        for im in images:
            sheet.paste(im.convert("L"), (margin, y))
            spans.append((y - gap // 2, y + im.height + gap // 2))
            y += im.height + gap
        out = [[] for _ in images]
        for ln in self._batch([sheet])[0]:
            mid = ln.y + ln.h / 2
            for i, (a, b) in enumerate(spans):
                if a <= mid < b:
                    out[i].append((ln.x, ln.text))
                    break
        return [" ".join(t for _, t in sorted(parts)) for parts in out]


def get_engine() -> OcrEngine:
    """Tesseract, если установлен; на Windows без него — встроенное распознавание."""
    cmd = os.getenv("TESSERACT_CMD") or shutil.which("tesseract")
    if cmd:
        try:
            langs = subprocess.run([cmd, "--list-langs"], capture_output=True, timeout=30).stdout.decode()
        except (OSError, subprocess.SubprocessError) as exc:
            raise OcrUnavailable(f"tesseract не запускается: {exc}") from exc
        if "rus" not in langs.split():
            raise OcrUnavailable("для tesseract не установлен русский язык (пакет tesseract-ocr-rus)")
        return TesseractEngine(cmd)
    if sys.platform == "win32":
        return WindowsOcrEngine()
    raise OcrUnavailable("не найден tesseract: установите tesseract-ocr и tesseract-ocr-rus")
