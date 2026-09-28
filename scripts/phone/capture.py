"""Capture the Monster Dictionary grid with an Android phone over ADB, scrolling until the end.

Only masked list images and cropped detail headers and form badges are written
locally. The full screen stays in memory; crops go only to local Ollama.
"""

from __future__ import annotations

import argparse
import base64
import html
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import uuid

from PIL import Image, ImageChops, ImageDraw, ImageStat


SCREEN_SIZE = (1440, 3200)
COLUMN_CENTERS = (190, 452, 714, 976, 1238)
GRID_ROWS = 7
CELLS_PER_SCREEN = len(COLUMN_CENTERS) * GRID_ROWS
ACCOUNT_MASK_BOTTOM = 925
LIST_CHECK_BOX = (0, 500, 1440, 900)
DETAIL_HEADER_BOX = (250, 225, 1200, 380)
FORM_BADGE_BOX = (1100, 220, 1440, 480)
# Measured on the 1440x3200 phone with the first row aligned under the search bar.
FIRST_LABEL_TOP = 1158
ROW_PITCH = 256.5
LIST_VIEW_TOP = 930
LIST_VIEW_BOTTOM = 2760
ICON_ABOVE_LABEL = 185
LABEL_BLOCK_HEIGHT = 45
TAP_ABOVE_LABEL = 120
# The "owned/total" counter floats over the bottom-right cells and hides their labels.
COUNTER_BOX = (880, 2630, 1360, 2745)
LIST_LABEL_HALF_WIDTH = 125
LIST_LABEL_MIN_BRIGHT_PIXELS = 1000
LIST_LABEL_MAX_BRIGHT_PIXELS = 5000
LABEL_BAND_MIN_MEAN = 40
LABEL_BAND_SMOOTHING = 3
LABEL_BAND_MIN_HEIGHT = 28
LABEL_TEXT_HEIGHT = 36
LABEL_ROWS_REQUIRED = 2
ROW_RESIDUAL_TOLERANCE = 6
ROW_MATCH_MAX_DIFFERENCE = 16.0
ROW_MATCH_MIN_MARGIN = 12.0
ROW_MATCH_NUDGE = 3
STILL_DIFFERENCE = 3.0
STILL_RETRIES = 6
RETURN_GRID_DIFFERENCE = 4.0
DRAG_X = 583
DRAG_START_Y = 2700
DRAG_STEPS = 30
DRAG_HOLD_SECONDS = 0.6
NO_MOVEMENT_OFFSET_TOLERANCE = 2
SCROLL_ATTEMPTS = 2
LABEL_BRIGHTNESS_THRESHOLD = 190
HEADER_BRIGHTNESS_THRESHOLD = 200
LIST_CHECK_THRESHOLD = 12.0
DETAIL_WAIT_SECONDS = 0.8
DETAIL_RETRIES = 5
DETAIL_HEADER_WHITE_PIXELS = 500
ADB_TIMEOUT_SECONDS = 25
OLLAMA_TIMEOUT_SECONDS = 180
OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
DEFAULT_MODEL = "qwen3.5:9b"
MAX_MONSTER_NUMBER = 99_999
MAX_FORM_LENGTH = 20


class CaptureError(RuntimeError):
    """A recoverable capture problem that should stop device automation."""


def adb_executable(explicit_path: str | None = None) -> str:
    if explicit_path:
        chosen = Path(explicit_path).expanduser()
        if chosen.is_file():
            return str(chosen)
        raise CaptureError(f"--adb で指定した adb.exe が見つかりません: {chosen}")

    bundled = Path(sys.executable).parent / "adb.exe"
    if bundled.is_file():
        return str(bundled)

    installed = shutil.which("adb")
    if installed:
        return installed

    sdk_roots = [
        os.environ.get("ANDROID_SDK_ROOT"),
        os.environ.get("ANDROID_HOME"),
    ]
    candidates = [Path(root) / "platform-tools" / "adb.exe" for root in sdk_roots if root]
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Android" / "Sdk" / "platform-tools" / "adb.exe")
    candidates.append(Path.home() / "AppData" / "Local" / "Android" / "Sdk" / "platform-tools" / "adb.exe")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise CaptureError("adb が見つかりません。Android SDK Platform Tools の場所を --adb で指定してください")


def run_adb(adb: str, *arguments: str) -> bytes:
    try:
        result = subprocess.run(
            [adb, *arguments],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=ADB_TIMEOUT_SECONDS,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise CaptureError(f"ADB 操作に失敗しました: {error}") from error
    return result.stdout


def capture_screen(adb: str) -> Image.Image:
    image_bytes = run_adb(adb, "exec-out", "screencap", "-p")
    try:
        with Image.open(io.BytesIO(image_bytes)) as image:
            screen = image.convert("RGB")
    except OSError as error:
        raise CaptureError("ADB の画面画像を読み取れませんでした") from error
    if screen.size != SCREEN_SIZE:
        raise CaptureError(f"画面サイズ {screen.size} は未対応です。対応サイズ: {SCREEN_SIZE}")
    return screen


def ensure_game_in_foreground(adb: str) -> None:
    activities = run_adb(adb, "shell", "dumpsys", "activity", "activities")
    active_lines = [line for line in activities.splitlines() if b"topResumedActivity=" in line]
    if not active_lines or b"jp.co.mixi.monsterstrike/" not in active_lines[-1]:
        raise CaptureError("モンストが前面にありません。図鑑一覧を開いてください")


def list_difference(baseline: Image.Image, current: Image.Image) -> float:
    baseline_region = baseline.crop(LIST_CHECK_BOX).resize((144, 40))
    current_region = current.crop(LIST_CHECK_BOX).resize((144, 40))
    difference = ImageChops.difference(baseline_region, current_region)
    return sum(ImageStat.Stat(difference).mean) / 3


def detail_header_visible(screen: Image.Image) -> bool:
    # ADB may capture the black transition frame before the game renders the header.
    brightness = screen.crop(DETAIL_HEADER_BOX).convert("L").histogram()
    return sum(brightness[HEADER_BRIGHTNESS_THRESHOLD:]) >= DETAIL_HEADER_WHITE_PIXELS


def label_band_tops(screen: Image.Image) -> list[int]:
    """Return the top y of each "No.xxxx" text band, found in the three left columns."""
    bright = screen.convert("L").point(lambda value: 255 if value >= LABEL_BRIGHTNESS_THRESHOLD else 0)
    band_width = LIST_LABEL_HALF_WIDTH * 2
    height = LIST_VIEW_BOTTOM - LIST_VIEW_TOP
    # The counter badge covers the right columns, so only the left three are measured.
    strip = Image.new("L", (band_width * 3, height))
    for index, center in enumerate(COLUMN_CENTERS[:3]):
        strip.paste(
            bright.crop((center - LIST_LABEL_HALF_WIDTH, LIST_VIEW_TOP, center + LIST_LABEL_HALF_WIDTH, LIST_VIEW_BOTTOM)),
            (index * band_width, 0),
        )
    raw_means = list(strip.resize((1, height), Image.Resampling.BOX).get_flattened_data())
    # Font strokes make single scanlines flicker below the threshold, so smooth over a few lines first.
    row_means = [
        sum(raw_means[max(0, position - LABEL_BAND_SMOOTHING) : position + LABEL_BAND_SMOOTHING + 1])
        / len(raw_means[max(0, position - LABEL_BAND_SMOOTHING) : position + LABEL_BAND_SMOOTHING + 1])
        for position in range(height)
    ]
    # A bright icon bottom can run straight into the label, so the band's lower edge is used: below every
    # label there is a dark gap before the next row. The implied top is returned for the row geometry.
    tops: list[int] = []
    band_start: int | None = None
    for position, mean in enumerate([*row_means, 0]):
        if mean >= LABEL_BAND_MIN_MEAN and band_start is None:
            band_start = position
        elif mean < LABEL_BAND_MIN_MEAN and band_start is not None:
            if position - band_start >= LABEL_BAND_MIN_HEIGHT:
                tops.append(LIST_VIEW_TOP + position - LABEL_TEXT_HEIGHT)
            band_start = None
    return tops


def grid_offset(screen: Image.Image) -> int:
    """How far the grid sits below its aligned position, in (-pitch/2, pitch/2]."""
    residuals = [
        top - (FIRST_LABEL_TOP + ROW_PITCH * round((top - FIRST_LABEL_TOP) / ROW_PITCH))
        for top in label_band_tops(screen)
    ]
    # A bright stripe inside an icon can pass as a band, so take the largest group of bands on one pitch.
    best_group: list[float] = []
    for reference in residuals:
        unwrapped = [residual - ROW_PITCH * round((residual - reference) / ROW_PITCH) for residual in residuals]
        group = sorted(residual for residual in unwrapped if abs(residual - reference) <= ROW_RESIDUAL_TOLERANCE)
        if len(group) > len(best_group):
            best_group = group
    if len(best_group) < LABEL_ROWS_REQUIRED or len(best_group) * 2 <= len(residuals):
        raise CaptureError("図鑑一覧の段を確認できません。No.順の一覧画面を開いてください")
    median = best_group[len(best_group) // 2]
    offset = median - ROW_PITCH * round(median / ROW_PITCH)
    if offset <= -ROW_PITCH / 2:
        offset += ROW_PITCH
    return round(offset)


def label_top(row: int, offset: int) -> int:
    return round(FIRST_LABEL_TOP + ROW_PITCH * (row - 1) + offset)


def visible_rows(offset: int) -> list[int]:
    # Only rows whose icon and label are both inside the list view are read or imported.
    return [
        row
        for row in range(1, GRID_ROWS + 1)
        if label_top(row, offset) - ICON_ABOVE_LABEL >= LIST_VIEW_TOP
        and label_top(row, offset) + LABEL_BLOCK_HEIGHT <= LIST_VIEW_BOTTOM
    ]


def label_box(row: int, column: int, offset: int) -> tuple[int, int, int, int]:
    top = label_top(row, offset)
    center = COLUMN_CENTERS[column]
    return (center - LIST_LABEL_HALF_WIDTH, top - 11, center + LIST_LABEL_HALF_WIDTH, top + LABEL_BLOCK_HEIGHT)


def under_counter(row: int, column: int, offset: int) -> bool:
    left, top, right, bottom = label_box(row, column, offset)
    return left < COUNTER_BOX[2] and right > COUNTER_BOX[0] and top < COUNTER_BOX[3] and bottom > COUNTER_BOX[1]


def has_label(screen: Image.Image, row: int, column: int, offset: int) -> bool:
    bright_pixels = sum(screen.crop(label_box(row, column, offset)).convert("L").histogram()[LABEL_BRIGHTNESS_THRESHOLD:])
    return LIST_LABEL_MIN_BRIGHT_PIXELS <= bright_pixels <= LIST_LABEL_MAX_BRIGHT_PIXELS


def row_signature(screen: Image.Image, row: int, offset: int, nudge: int = 0) -> Image.Image:
    # Left three icons and labels; the right two can be hidden by the counter badge.
    top = label_top(row, offset) + nudge
    return screen.crop((60, top - ICON_ABOVE_LABEL, 830, top + 40)).convert("L").resize((154, 45))


def row_difference(signature: Image.Image, screen: Image.Image, row: int, offset: int) -> float:
    # The measured offset can be a pixel or two off, so compare at the best of a few nearby positions.
    return min(
        image_difference(signature, row_signature(screen, row, offset, nudge))
        for nudge in range(-ROW_MATCH_NUDGE, ROW_MATCH_NUDGE + 1)
    )


def image_difference(first: Image.Image, second: Image.Image) -> float:
    return ImageStat.Stat(ImageChops.difference(first, second)).mean[0]


def find_row(screen: Image.Image, offset: int, signature: Image.Image) -> int | None:
    """Return the only visible row that matches the signature, or None if none or several do."""
    differences = sorted((row_difference(signature, screen, row, offset), row) for row in visible_rows(offset))
    if not differences or differences[0][0] > ROW_MATCH_MAX_DIFFERENCE:
        return None
    if len(differences) > 1 and differences[1][0] - differences[0][0] < ROW_MATCH_MIN_MARGIN:
        return None
    return differences[0][1]


def grid_region(screen: Image.Image) -> Image.Image:
    return screen.crop((0, LIST_VIEW_TOP, SCREEN_SIZE[0], COUNTER_BOX[1])).convert("L").resize((180, 212))


def wait_until_still(adb: str) -> Image.Image:
    previous = capture_screen(adb)
    for _ in range(STILL_RETRIES):
        time.sleep(DETAIL_WAIT_SECONDS / 2)
        current = capture_screen(adb)
        if image_difference(grid_region(previous), grid_region(current)) <= STILL_DIFFERENCE:
            return current
        previous = current
    raise CaptureError("スクロール後に一覧が止まりませんでした。スマホの画面を確認してください")


def drag_list_up(adb: str, distance: int) -> None:
    # Pausing before lifting the finger removes the fling, so the list moves exactly by the drag distance.
    commands = [f"input motionevent DOWN {DRAG_X} {DRAG_START_Y}"]
    commands += [
        f"input motionevent MOVE {DRAG_X} {round(DRAG_START_Y - distance * step / DRAG_STEPS)}"
        for step in range(1, DRAG_STEPS + 1)
    ]
    commands += [f"sleep {DRAG_HOLD_SECONDS}", f"input motionevent UP {DRAG_X} {DRAG_START_Y - distance}"]
    run_adb(adb, "shell", "; ".join(commands))


def aligned_list_image(screen: Image.Image, offset: int, rows: list[int]) -> Image.Image:
    """Shift the list so the icon importer's fixed grid fits, and black out anything not fully visible."""
    masked = screen.copy()
    ImageDraw.Draw(masked).rectangle((0, 0, masked.width, ACCOUNT_MASK_BOTTOM), fill="black")
    aligned = Image.new("RGB", masked.size, "black")
    aligned.paste(masked, (0, -offset))
    draw = ImageDraw.Draw(aligned)
    for row in range(1, GRID_ROWS + 1):
        if row not in rows:
            top = label_top(row, 0)
            draw.rectangle((0, top - ICON_ABOVE_LABEL - 10, aligned.width, top + LABEL_BLOCK_HEIGHT + 10), fill="black")
    return aligned


def wait_for_detail(adb: str, baseline: Image.Image) -> Image.Image:
    for attempt in range(DETAIL_RETRIES):
        time.sleep(DETAIL_WAIT_SECONDS if attempt == 0 else DETAIL_WAIT_SECONDS / 2)
        screen = capture_screen(adb)
        if list_difference(baseline, screen) > LIST_CHECK_THRESHOLD and detail_header_visible(screen):
            return screen
    raise CaptureError("詳細画面が開きませんでした。アイコンの位置かゲームの状態を確認してください")


def return_to_list(adb: str, baseline: Image.Image) -> None:
    run_adb(adb, "shell", "input", "keyevent", "KEYCODE_BACK")
    for _ in range(DETAIL_RETRIES):
        time.sleep(DETAIL_WAIT_SECONDS / 2)
        screen = capture_screen(adb)
        # The grid must also be where it was, or the next taps would hit different cells.
        if (
            list_difference(baseline, screen) <= LIST_CHECK_THRESHOLD
            and image_difference(grid_region(baseline), grid_region(screen)) <= RETURN_GRID_DIFFERENCE
        ):
            return
    raise CaptureError("一覧画面に同じ位置で戻れませんでした。スマホの画面を確認してください")


def png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def ask_ollama(image: Image.Image, model: str, prompt: str, max_tokens: int) -> dict[str, object]:
    request_body = {
        "model": model,
        "prompt": prompt,
        "images": [base64.b64encode(png_bytes(image)).decode("ascii")],
        "stream": False,
        "think": False,
        "format": "json",
        "options": {"temperature": 0, "num_predict": max_tokens},
        "keep_alive": "5m",
    }
    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(request_body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=OLLAMA_TIMEOUT_SECONDS) as response:
            result = json.load(response)
        recognized = json.loads(result["response"])
    except (urllib.error.URLError, TimeoutError, ValueError, TypeError, KeyError) as error:
        raise CaptureError(f"ローカル Ollama で文字を読めませんでした: {error}") from error

    if not isinstance(recognized, dict):
        raise CaptureError("ローカル Ollama の応答がJSONの項目形式ではありません")
    return recognized


def add_title_space(name: str, raw_title: object, raw_core_name: object) -> str:
    if not isinstance(raw_title, str) or not isinstance(raw_core_name, str):
        return name
    title = re.sub(r"\s+", " ", raw_title).strip()
    core_name = re.sub(r"\s+", " ", raw_core_name).strip()
    if not title or not core_name:
        return name
    # A split is only a formatting suggestion; it must never change the OCR text itself.
    if re.sub(r"\s+", "", title + core_name) != re.sub(r"\s+", "", name):
        return name
    return f"{title} {core_name}"


def neighboring_name_suggestion(candidate: dict[str, object], candidates: list[dict[str, object]]) -> str | None:
    name = candidate.get("name")
    number = candidate.get("monster_no")
    if not isinstance(name, str) or not isinstance(number, int) or " " in name:
        return None
    neighboring_names = [
        other["name"].rsplit(" ", 1)[-1]
        for other in candidates
        if isinstance(other.get("monster_no"), int)
        and abs(number - other["monster_no"]) == 1
        and isinstance(other.get("name"), str)
    ]
    for core_name in sorted(neighboring_names, key=len, reverse=True):
        title = name[: -len(core_name)] if core_name and name.endswith(core_name) else ""
        if len(core_name) >= 3 and len(title) >= 2:
            return f"{title} {core_name}"
    return None


def add_neighbor_spaces(candidates: list[dict[str, object]]) -> list[dict[str, object]]:
    refined_candidates: list[dict[str, object]] = []
    for candidate in candidates:
        refined = dict(candidate)
        suggestion = neighboring_name_suggestion(candidate, candidates)
        if suggestion:
            refined["original_name"] = refined["name"]
            refined["name"] = suggestion
        refined_candidates.append(refined)
    return refined_candidates


def read_header(header: Image.Image, model: str) -> tuple[int, str]:
    recognized = ask_ollama(
        header,
        model,
        "Read the monster number and the exact Japanese character name printed in this game header. "
        "Return a JSON object with keys no, name, title, and core_name. "
        "name is the complete printed name. title is the descriptive epithet before the core character name, "
        "or an empty string if none. core_name is the character name without that epithet. "
        "Split a title even when the printed text has no visible space at the boundary. "
        "Keep every character and punctuation mark in the complete name. Do not infer from artwork or guess unreadable text.",
        180,
    )

    raw_number = recognized.get("no")
    raw_name = recognized.get("name")
    normalized_number = unicodedata.normalize("NFKC", str(raw_number).strip())
    normalized_number = re.sub(r"^No\.?\s*", "", normalized_number, flags=re.IGNORECASE)
    if not normalized_number.isdecimal():
        raise CaptureError(f"詳細画面の No を読めませんでした: {raw_number!r}")
    monster_number = int(normalized_number)
    if not 1 <= monster_number <= MAX_MONSTER_NUMBER:
        raise CaptureError(f"詳細画面の No が範囲外です: {monster_number}")
    name = re.sub(r"\s+", " ", raw_name).strip() if isinstance(raw_name, str) else ""
    name = add_title_space(name, recognized.get("title"), recognized.get("core_name"))
    return monster_number, name


def read_form(badge: Image.Image, model: str) -> str:
    recognized = ask_ollama(
        badge,
        model,
        "Read only the Japanese evolution form label directly below the round character icon. "
        "Return a JSON object with key form. Examples: 進化前, 獣神化・改. "
        "If the label is unreadable, return an empty string. Do not infer from artwork.",
        80,
    )
    raw_form = next(
        (
            value
            for key in ("form", "text_content", "text")
            if isinstance(value := recognized.get(key), str) and value.strip()
        ),
        "",
    )
    form = re.sub(r"\s+", "", raw_form).strip("「」『』\"'")
    return form if len(form) <= MAX_FORM_LENGTH and form not in ("null", "不明", "読めない") else ""


def save_image_new(path: Path, image: Image.Image) -> None:
    with path.open("xb") as output:
        image.save(output, format="PNG")


def create_output_directory() -> Path:
    root = Path(__file__).resolve().parents[2] / ".crawl-state" / "phone-import"
    root.mkdir(parents=True, exist_ok=True)
    directory = root / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    directory.mkdir(exist_ok=False)
    return directory


def append_candidate(path: Path, candidate: dict[str, object]) -> None:
    with path.open("a", encoding="utf-8", newline="") as output:
        output.write(json.dumps(candidate, ensure_ascii=False) + "\n")


def save_candidates_new(path: Path, candidates: list[dict[str, object]]) -> None:
    with path.open("x", encoding="utf-8", newline="") as output:
        for candidate in candidates:
            output.write(json.dumps(candidate, ensure_ascii=False) + "\n")


def render_review(path: Path, candidates: list[dict[str, object]], failure: str | None) -> None:
    rows: list[str] = []
    for candidate in candidates:
        image_path = path.parent / str(candidate["header_image"])
        image_data = base64.b64encode(image_path.read_bytes()).decode("ascii")
        form_image_name = candidate.get("form_image")
        form_preview = ""
        if form_image_name:
            form_image_data = base64.b64encode((path.parent / str(form_image_name)).read_bytes()).decode("ascii")
            form_preview = f"<img src='data:image/png;base64,{form_image_data}' alt='右上の形態表示'>"
        screen_number = candidate.get("screen")
        cell_number = f"{int(screen_number)}-{int(candidate['cell'])}" if screen_number else str(int(candidate["cell"]))
        monster_number = html.escape(str(candidate.get("monster_no", "")), quote=True)
        name = html.escape(str(candidate.get("name", "")), quote=True)
        original_name = candidate.get("original_name")
        original_note = (
            f"<small class='original-name'>変更前: {html.escape(original_name)}</small>"
            if isinstance(original_name, str) and original_name != candidate.get("name") else ""
        )
        form = html.escape(str(candidate.get("form", "")), quote=True)
        rows.append(
            "<tr>"
            f"<td>{cell_number}</td>"
            f"<td><img src='data:image/png;base64,{image_data}' alt='詳細画面上部'></td>"
            f"<td><input class='monster-no' type='number' min='1' max='{MAX_MONSTER_NUMBER}' value='{monster_number}'></td>"
            f"<td><input class='name' value='{name}'>{original_note}</td>"
            f"<td>{form_preview}</td>"
            f"<td><input class='form' value='{form}' placeholder='例: 獣神化・改'></td>"
            f"<td><label class='checkbox-target'><input class='group-selected' type='checkbox' aria-label='{cell_number}番を同キャラ候補に選択'><span>選択</span></label></td>"
            "<td><input class='family' placeholder='空欄なら既存値／名前を使用'></td>"
            "<td class='issues'></td>"
            f"<td><label class='checkbox-target'><input class='confirmed' type='checkbox' aria-label='{cell_number}番を確認済みにする'><span>確認</span></label></td>"
            "</tr>"
        )
    failure_message = f"<p class='failure'>途中で停止: {html.escape(failure)}</p>" if failure else ""
    document = """<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><title>図鑑の名前を確認</title>
<style>
body{font-family:system-ui,sans-serif;max-width:1400px;margin:2rem auto;padding:0 1rem;color:#222}
p{line-height:1.6}table{border-collapse:collapse;width:100%}th,td{border:1px solid #ccc;padding:.5rem;vertical-align:middle}
th{background:#f4f4f4}td img{width:min(470px,40vw);height:auto}td img[alt='右上の形態表示']{width:220px}input{font:inherit;box-sizing:border-box;max-width:100%}
input.name,input.family{width:17rem}.failure{color:#a00}button{font:inherit;padding:.6rem 1rem;margin:1rem 0}
.original-name{display:block;color:#666;margin-top:.3rem}
.group-tools{display:flex;flex-wrap:wrap;align-items:center;gap:.6rem;margin:1rem 0}.group-tools input{width:17rem;padding:.4rem}
.checkbox-target{display:inline-flex;align-items:center;justify-content:center;gap:.35rem;min-width:64px;min-height:48px;cursor:pointer}
.checkbox-target input{width:26px;height:26px;accent-color:#2563eb;cursor:pointer}.checkbox-target span{font-size:.85rem}
th .checkbox-target{min-height:32px;font-weight:normal}
tbody tr.has-issues{background:#fff7e0}tbody tr:has(.group-selected:checked){background:#eff6ff}
td.issues{color:#9a4b00;font-size:.85rem;min-width:9rem}input.family.suggested{background:#f3f7ff;border:1px dashed #7a9cd6}
#summary{font-weight:bold}
</style></head><body><h1>図鑑の名前を確認</h1>
<p>画像を見て No・名前・形態の候補を確認し、正しい行だけ「確認済み」を選んでください。同キャラキーは空欄なら既存値を残し、新規登録なら名前を使います。既存キャラの名前と形態は CSV 取り込みで更新されます。</p>
FAILURE
<p>同キャラキーには候補（点線の枠）を最初から入れています。形態が「〜前」の行は名前そのもの、それ以外は名前の最後の半角スペースより後ろ、スペースがなければ「：」より前です。名前や形態を直すと候補も付け直し、自分で入力したキーは変えません。どれにも当てはまらない行は「キー未定」として黄色で示します。</p>
<p>黄色の行は「要確認」の理由を見て直してください。形態違いをまとめ直すときは「まとめる」で行を選びます（見出しで全選択、Shift を押しながらで範囲選択）。前形態が1件だけ含まれていれば、その名前を共通キーにできます。実の被り判定はアプリの設定に従います。</p>
<div class="group-tools"><button id="apply-preform" type="button">前形態の名前でまとめる</button><label for="group-key">別のキーを使う</label><input id="group-key" placeholder="例: 三日月宗近"><button id="apply-group" type="button">入力キーで設定</button></div>
<p id="group-message" role="status"></p>
<p id="summary" role="status"></p>
<div class="group-tools"><button id="confirm-clean" type="button">黄色でない行をすべて確認済みにする</button></div>
<table><thead><tr><th>マス</th><th>詳細画面上部</th><th>図鑑No</th><th>名前</th><th>右上表示</th><th>形態候補</th><th>まとめる<br><label class="checkbox-target"><input id="select-all" type="checkbox" aria-label="すべての行を選択"><span>全選択</span></label></th><th>同キャラキー</th><th>要確認</th><th>確認済み</th></tr></thead>
<tbody>ROWS</tbody></table>
<button id="download" type="button">確認済みのCSVを保存</button>
<p id="message" role="status"></p>
<script>
// Variant kanji the OCR and the game mix up; rows whose keys differ only by these are flagged, never merged.
const KANJI_VARIANTS = [['條','条'],['樓','楼'],['霸','覇'],['澤','沢'],['國','国'],['邊','辺'],['邉','辺'],['齊','斉'],['齋','斎'],
  ['櫻','桜'],['龍','竜'],['髙','高'],['﨑','崎'],['濱','浜'],['廣','広'],['實','実'],['藏','蔵'],['學','学'],['會','会'],['眞','真'],
  ['氣','気'],['惠','恵'],['戀','恋'],['聲','声'],['黑','黒'],['圓','円'],['劍','剣'],['將','将'],['鐵','鉄'],['壽','寿'],['緣','縁']];
const SUSPICIOUS_CHARACTERS = ['/', '?', '？', '□', '■', '〓', '\\ufffd'];
const tableRows = [...document.querySelectorAll('tbody tr')];
const field = (row, className) => row.querySelector('.' + className);
let shiftHeld = false;
let lastGroupIndex = null;
function quoteCsv(value) { return '"' + String(value).replace(/"/g, '""') + '"'; }
function isPreform(form) { return form.replace(/\\s/g, '').endsWith('前'); }
function familySuggestion(name, form) {
  const trimmed = name.trim();
  if (!trimmed) return '';
  if (isPreform(form)) return trimmed;
  const boundary = trimmed.lastIndexOf(' ');
  if (boundary > 0 && boundary < trimmed.length - 1) return trimmed.slice(boundary + 1);
  const colon = trimmed.search(/[：:]/);
  if (colon > 0) return trimmed.slice(0, colon).trim();
  return '';
}
function looseKey(text) {
  let normalized = text.normalize('NFKC').replace(/\\s/g, '');
  for (const [variant, common] of KANJI_VARIANTS) normalized = normalized.split(variant).join(common);
  return normalized;
}
function refreshSuggestion(row) {
  const family = field(row, 'family');
  if (family.dataset.manual === 'true') return;
  family.value = familySuggestion(field(row, 'name').value, field(row, 'form').value);
  family.classList.toggle('suggested', family.value !== '');
}
function setFamily(row, key) {
  const family = field(row, 'family');
  family.value = key;
  family.dataset.manual = 'true';
  family.classList.remove('suggested');
}
function validNumber(row) {
  const number = field(row, 'monster-no').value.trim();
  if (!/^\\d+$/.test(number) || Number(number) < 1 || Number(number) > 99999) return '';
  return String(Number(number));
}
function refreshIssues() {
  const numberCounts = new Map();
  const familySpellings = new Map();
  for (const row of tableRows) {
    const number = validNumber(row);
    if (number) numberCounts.set(number, (numberCounts.get(number) || 0) + 1);
    const family = field(row, 'family').value.trim();
    if (!family) continue;
    const key = looseKey(family);
    if (!familySpellings.has(key)) familySpellings.set(key, new Set());
    familySpellings.get(key).add(family);
  }
  let flagged = 0;
  for (const row of tableRows) {
    const issues = [];
    const number = validNumber(row);
    if (!number) issues.push('Noを確認');
    else if (numberCounts.get(number) > 1) issues.push('No重複');
    const name = field(row, 'name').value.trim();
    if (!name) issues.push('名前が空');
    const oddCharacters = SUSPICIOUS_CHARACTERS.filter(character => name.includes(character));
    if (oddCharacters.length) issues.push('誤読の疑い: ' + oddCharacters.join(' '));
    if (!field(row, 'form').value.trim()) issues.push('形態が空');
    const familyInput = field(row, 'family');
    const family = familyInput.value.trim();
    if (!family && familyInput.dataset.manual !== 'true') issues.push('キー未定（名前にスペースを入れるかキーを入力）');
    if (family) {
      const spellings = familySpellings.get(looseKey(family));
      if (spellings.size > 1) issues.push('表記ゆれ: ' + [...spellings].join(' / '));
    }
    field(row, 'issues').textContent = issues.join('、');
    row.classList.toggle('has-issues', issues.length > 0);
    if (issues.length) flagged++;
  }
  document.getElementById('summary').textContent = '要確認 ' + flagged + '件 / 全' + tableRows.length + '件';
}
function syncSelectAll() {
  const selectAll = document.getElementById('select-all');
  const selectedCount = tableRows.filter(row => field(row, 'group-selected').checked).length;
  selectAll.checked = selectedCount > 0 && selectedCount === tableRows.length;
  selectAll.indeterminate = selectedCount > 0 && selectedCount < tableRows.length;
}
function selectedGroupRows() {
  return tableRows.filter(row => field(row, 'group-selected').checked);
}
function applyFamilyKey(rows, key) {
  for (const row of rows) {
    setFamily(row, key);
    field(row, 'group-selected').checked = false;
  }
  syncSelectAll();
  refreshIssues();
  document.getElementById('group-message').textContent = rows.length + '件に「' + key + '」を設定しました。';
}
document.addEventListener('keydown', event => { if (event.key === 'Shift') shiftHeld = true; });
document.addEventListener('keyup', event => { if (event.key === 'Shift') shiftHeld = false; });
window.addEventListener('blur', () => { shiftHeld = false; });
document.querySelector('tbody').addEventListener('input', event => {
  const row = event.target.closest('tr');
  if (!row) return;
  if (event.target.classList.contains('family')) {
    event.target.dataset.manual = 'true';
    event.target.classList.remove('suggested');
  } else if (event.target.classList.contains('name') || event.target.classList.contains('form')) {
    refreshSuggestion(row);
  }
  refreshIssues();
});
document.querySelector('tbody').addEventListener('change', event => {
  if (!event.target.classList.contains('group-selected')) return;
  const index = tableRows.indexOf(event.target.closest('tr'));
  if (shiftHeld && lastGroupIndex !== null) {
    for (let current = Math.min(index, lastGroupIndex); current <= Math.max(index, lastGroupIndex); current++) {
      field(tableRows[current], 'group-selected').checked = event.target.checked;
    }
  }
  lastGroupIndex = index;
  syncSelectAll();
});
document.getElementById('select-all').addEventListener('change', event => {
  for (const row of tableRows) field(row, 'group-selected').checked = event.target.checked;
  lastGroupIndex = null;
});
document.getElementById('confirm-clean').addEventListener('click', () => {
  let confirmedCount = 0;
  for (const row of tableRows) {
    if (row.classList.contains('has-issues')) continue;
    field(row, 'confirmed').checked = true;
    confirmedCount++;
  }
  document.getElementById('message').textContent = confirmedCount + '件を確認済みにしました。黄色の行は個別に確認してください。';
});
document.getElementById('apply-group').addEventListener('click', () => {
  const selected = selectedGroupRows();
  const key = document.getElementById('group-key').value.trim();
  const message = document.getElementById('group-message');
  if (selected.length < 1) { message.textContent = 'キーを設定する行を選んでください。'; return; }
  if (!key) { message.textContent = '共通の同キャラキーを入力してください。'; return; }
  applyFamilyKey(selected, key);
  document.getElementById('group-key').value = '';
});
document.getElementById('apply-preform').addEventListener('click', () => {
  const selected = selectedGroupRows();
  const message = document.getElementById('group-message');
  if (selected.length < 2) { message.textContent = '同じキャラの行を2件以上選んでください。'; return; }
  const preforms = selected.filter(row => isPreform(field(row, 'form').value));
  if (preforms.length !== 1) {
    message.textContent = '選択した行に前形態が1件だけ必要です。形態欄を確認するか、別のキーを入力してください。';
    return;
  }
  const key = preforms[0].querySelector('.name').value.trim();
  if (!key) { message.textContent = '前形態の名前を確認してください。'; return; }
  applyFamilyKey(selected, key);
});
document.getElementById('download').addEventListener('click', () => {
  if (document.querySelector('.group-selected:checked')) {
    document.getElementById('message').textContent = '「まとめる」の選択が残っています。共通キーを適用するか選択を外してからCSVを保存してください。';
    return;
  }
  const flaggedConfirmed = tableRows.filter(row => field(row, 'confirmed').checked && row.classList.contains('has-issues')).length;
  if (flaggedConfirmed && !window.confirm('黄色（要確認）のまま確認済みにした行が' + flaggedConfirmed + '件あります。このまま保存しますか？')) {
    return;
  }
  const records = [];
  const seenNumbers = new Set();
  for (const row of document.querySelectorAll('tbody tr')) {
    if (!row.querySelector('.confirmed').checked) continue;
    const number = row.querySelector('.monster-no').value.trim();
    const name = row.querySelector('.name').value.trim();
    const form = row.querySelector('.form').value.trim();
    const family = row.querySelector('.family').value.trim();
    if (!/^\\d+$/.test(number) || Number(number) < 1 || Number(number) > 99999 || !name) {
      document.getElementById('message').textContent = '確認済み行の図鑑No・名前を確認してください。';
      return;
    }
    const normalizedNumber = String(Number(number));
    if (seenNumbers.has(normalizedNumber)) {
      document.getElementById('message').textContent = 'No.' + normalizedNumber + ' が重複しています。誤読を直すか片方の確認を外してください。';
      return;
    }
    seenNumbers.add(normalizedNumber);
    records.push([number, name, form, family].map(quoteCsv).join(','));
  }
  if (!records.length) { document.getElementById('message').textContent = '確認済みの行がありません。'; return; }
  const csv = '\\ufeffmonster_no,name,form,family_key\\r\\n' + records.join('\\r\\n') + '\\r\\n';
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([csv], {type:'text/csv;charset=utf-8'}));
  link.download = 'characters-reviewed.csv';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  document.getElementById('message').textContent = records.length + '件のCSVを保存しました。';
});
tableRows.forEach(refreshSuggestion);
refreshIssues();
</script></body></html>"""
    with path.open("x", encoding="utf-8", newline="") as output:
        output.write(document.replace("FAILURE", failure_message).replace("ROWS", "".join(rows)))


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-cell", type=int, default=1, help="最初の画面の開始マス。左上が1、右下が35")
    parser.add_argument("--count", type=int, help="読むマスの合計数の上限。省略すると制限なし")
    parser.add_argument("--screens", type=int, help="読む画面数の上限。1なら自動スクロールしない。省略すると一覧の終わりまで")
    parser.add_argument("--until-no", type=int, help="この No を越えたら止める（降順ならこれより小さい No で終了）。その No 自体は読む")
    parser.add_argument("--order", choices=("desc", "asc"), default="desc", help="図鑑のNo順。既定は降順(desc)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="ローカル Ollama の画像対応モデル")
    parser.add_argument("--adb", help="adb.exe のフルパス。自動検出できない場合に指定")
    arguments = parser.parse_args()
    if not 1 <= arguments.start_cell <= CELLS_PER_SCREEN:
        parser.error("--start-cell は 1〜35 で指定してください")
    if arguments.count is not None and arguments.count < 1:
        parser.error("--count は1以上で指定してください")
    if arguments.screens is not None and arguments.screens < 1:
        parser.error("--screens は1以上で指定してください")
    if arguments.until_no is not None and not 1 <= arguments.until_no <= MAX_MONSTER_NUMBER:
        parser.error(f"--until-no は 1〜{MAX_MONSTER_NUMBER} で指定してください")
    return arguments


def past_until(monster_number: int, until_number: int | None, order: str) -> bool:
    if until_number is None:
        return False
    return monster_number < until_number if order == "desc" else monster_number > until_number


def capture_cell(
    adb: str,
    baseline: Image.Image,
    tap: tuple[int, int],
    screen_number: int,
    cell_number: int,
    output_directory: Path,
    arguments: argparse.Namespace,
    candidates: list[dict[str, object]],
) -> tuple[dict[str, object], bool]:
    """Open one cell, read it, and come back. The flag is True when its No is past --until-no."""
    run_adb(adb, "shell", "input", "tap", str(tap[0]), str(tap[1]))
    opened_detail = False
    try:
        detail = wait_for_detail(adb, baseline)
        opened_detail = True
        header = detail.crop(DETAIL_HEADER_BOX)
        badge = detail.crop(FORM_BADGE_BOX)
        header_file = f"header-{screen_number:02d}-{cell_number:02d}.png"
        badge_file = f"form-{screen_number:02d}-{cell_number:02d}.png"
        save_image_new(output_directory / header_file, header)
        save_image_new(output_directory / badge_file, badge)
        candidate: dict[str, object] = {
            "screen": screen_number,
            "cell": cell_number,
            "monster_no": "",
            "name": "",
            "form": "",
            "header_image": header_file,
            "form_image": badge_file,
        }
        beyond_range = False
        try:
            monster_number, name = read_header(header, arguments.model)
            candidate["monster_no"] = monster_number
            candidate["name"] = name
            beyond_range = past_until(monster_number, arguments.until_no, arguments.order)
            if not beyond_range:
                candidate["form"] = read_form(badge, arguments.model)
        finally:
            # Keep partial reads for manual fixing, but never a monster outside the requested range.
            if not beyond_range:
                candidates.append(candidate)
                append_candidate(output_directory / "candidates.jsonl", candidate)
        return candidate, beyond_range
    finally:
        if opened_detail:
            return_to_list(adb, baseline)


def scroll_to_next_screen(
    adb: str, baseline: Image.Image, offset: int, reference_row: int
) -> tuple[Image.Image, int, int] | None:
    """Scroll so the last read row comes to the top, and prove it did by finding that row again.

    Returns the new screen, its grid offset, and the row where the last read row now is.
    None means the list did not move: the end of the list.
    """
    signature = row_signature(baseline, reference_row, offset)
    distance = label_top(reference_row, offset) - FIRST_LABEL_TOP
    for _ in range(SCROLL_ATTEMPTS):
        drag_list_up(adb, distance)
        screen = wait_until_still(adb)
        new_offset = grid_offset(screen)
        matched_row = find_row(screen, new_offset, signature)
        if matched_row is None:
            raise CaptureError("スクロール後に前の画面の最後の段が見つかりません。取りこぼしを避けるため止めました")
        if matched_row > reference_row:
            raise CaptureError("一覧が逆向きに動きました。スマホの画面を確認してください")
        if matched_row < reference_row or abs(new_offset - offset) > NO_MOVEMENT_OFFSET_TOLERANCE:
            return screen, new_offset, matched_row
    return None


def ensure_number_order(monster_number: int, previous_number: int | None, order: str) -> None:
    if previous_number is None:
        return
    if (order == "desc" and monster_number < previous_number) or (
        order == "asc" and monster_number > previous_number
    ):
        return
    direction = "小さく" if order == "desc" else "大きく"
    raise CaptureError(
        f"No.{monster_number} が前の No.{previous_number} より{direction}なっていません。"
        "表示順、誤読、タップ位置を確認してください"
    )


def main() -> int:
    arguments = parse_arguments()
    try:
        adb = adb_executable(arguments.adb)
        if run_adb(adb, "get-state").strip() != b"device":
            raise CaptureError("ADB の接続を確認してください")
        ensure_game_in_foreground(adb)
        baseline = capture_screen(adb)
        offset = grid_offset(baseline)
        output_directory = create_output_directory()
    except CaptureError as error:
        print(f"開始できません: {error}", file=sys.stderr)
        return 1

    candidates: list[dict[str, object]] = []
    list_files: list[str] = []
    failure: str | None = None
    finished_reason = ""
    previous_number: int | None = None
    screen_number = 1
    rows_to_read = visible_rows(offset)
    try:
        while not finished_reason:
            list_file = f"list-{screen_number:02d}.png"
            save_image_new(output_directory / list_file, aligned_list_image(baseline, offset, visible_rows(offset)))
            list_files.append(list_file)

            cells = [
                (row, column, (row - 1) * len(COLUMN_CENTERS) + column + 1)
                for row in rows_to_read
                for column in range(len(COLUMN_CENTERS))
            ]
            if screen_number == 1:
                cells = [cell for cell in cells if cell[2] >= arguments.start_cell]
            # Cells after the last label are the empty end of the list. Cells under the counter cannot be judged.
            present = [has_label(baseline, row, column, offset) or under_counter(row, column, offset) for row, column, _ in cells]
            last_present = max((index for index, is_present in enumerate(present) if is_present), default=-1)
            empty_tail = last_present < len(cells) - 1

            for row, column, cell_number in cells[: last_present + 1]:
                if arguments.count is not None and len(candidates) >= arguments.count:
                    finished_reason = f"指定の {arguments.count} 件を読みました"
                    break
                print(f"画面{screen_number} マス{cell_number}: 詳細画面を開きます", flush=True)
                tap = (COLUMN_CENTERS[column], label_top(row, offset) - TAP_ABOVE_LABEL)
                candidate, beyond_range = capture_cell(
                    adb, baseline, tap, screen_number, cell_number, output_directory, arguments, candidates
                )
                monster_number = int(candidate["monster_no"])
                if beyond_range:
                    finished_reason = f"No.{monster_number} が --until-no の範囲を越えたので終了しました"
                    break
                ensure_number_order(monster_number, previous_number, arguments.order)
                previous_number = monster_number
                print(f"  No.{monster_number}: {candidate['name'] or '名前待ち'} / {candidate['form'] or '形態待ち'}", flush=True)
            if finished_reason:
                break
            if arguments.screens is not None and screen_number >= arguments.screens:
                finished_reason = f"指定の {arguments.screens} 画面を読みました"
                break

            print("次の画面へスクロールします", flush=True)
            scrolled = scroll_to_next_screen(adb, baseline, offset, max(visible_rows(offset)))
            if scrolled is None:
                finished_reason = "一覧の終わりまで読みました"
                break
            if empty_tail:
                raise CaptureError("ラベルの見えないマスがありましたが、一覧はまだ続いています。暗い表示などを確認してください")
            baseline, offset, matched_row = scrolled
            rows_to_read = [row for row in visible_rows(offset) if row > matched_row]
            screen_number += 1
    except (CaptureError, KeyboardInterrupt) as error:
        failure = "ユーザー操作で中断" if isinstance(error, KeyboardInterrupt) else str(error)
        print(f"停止: {failure}", file=sys.stderr)

    review_candidates = add_neighbor_spaces(candidates)
    save_candidates_new(output_directory / "candidates-suggested.jsonl", review_candidates)
    render_review(output_directory / "review.html", review_candidates, failure)
    if finished_reason:
        print(finished_reason)
    print(f"読んだマス: {len(candidates)} 件 / 画面: {screen_number}")
    print(f"一覧画像: {', '.join(str(output_directory / name) for name in list_files)}")
    print(f"確認画面: {output_directory / 'review.html'}")
    return 1 if failure else 0


if __name__ == "__main__":
    sys.exit(main())
