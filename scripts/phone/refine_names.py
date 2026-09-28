"""Suggest title/name spacing for a saved phone scan without changing its files."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import time
import uuid

from PIL import Image

from capture import CaptureError, DEFAULT_MODEL, neighboring_name_suggestion, read_header, render_review, save_candidates_new


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="candidates.jsonl と header-*.png があるスキャン結果フォルダ")
    parser.add_argument("--source", default="candidates.jsonl", help="読み込む候補ファイル名。既定は candidates.jsonl")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="ローカル Ollama の画像対応モデル")
    parser.add_argument("--no-ocr", action="store_true", help="連番の名前から分かるスペースだけを提案する")
    arguments = parser.parse_args()
    directory = arguments.directory.resolve()
    candidate_path = directory / arguments.source

    try:
        with candidate_path.open("r", encoding="utf-8") as input_file:
            candidates = [json.loads(line) for line in input_file if line.strip()]
    except (OSError, ValueError) as error:
        print(f"候補を読めません: {error}", file=sys.stderr)
        return 1
    if not candidates:
        print("候補がありません", file=sys.stderr)
        return 1

    refined_candidates: list[dict[str, object]] = []
    changed_count = 0
    for candidate in candidates:
        refined = dict(candidate)
        original_name = candidate.get("name")
        monster_number = candidate.get("monster_no")
        header_image = candidate.get("header_image")
        neighbor_suggestion = neighboring_name_suggestion(candidate, candidates)
        if neighbor_suggestion:
            refined["name"] = neighbor_suggestion
            refined["original_name"] = original_name
            changed_count += 1
            print(f"No.{monster_number}: 連番からスペース候補を追加", flush=True)
        elif not arguments.no_ocr and isinstance(original_name, str) and original_name and " " not in original_name and (
            isinstance(monster_number, int) and isinstance(header_image, str)
        ):
            try:
                with Image.open(directory / header_image) as image:
                    recognized_number, suggested_name = read_header(image, arguments.model)
                if recognized_number == monster_number and (
                    re.sub(r"\s+", "", suggested_name) == re.sub(r"\s+", "", original_name)
                ) and suggested_name != original_name:
                    refined["name"] = suggested_name
                    refined["original_name"] = original_name
                    changed_count += 1
                    print(f"No.{monster_number}: スペース候補を追加", flush=True)
            except (CaptureError, OSError) as error:
                print(f"No.{monster_number}: 再認識を見送りました: {error}", file=sys.stderr, flush=True)
        refined_candidates.append(refined)

    suffix = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    review_path = directory / f"review-spaces-{suffix}.html"
    candidate_output_path = directory / f"candidates-spaces-{suffix}.jsonl"
    try:
        save_candidates_new(candidate_output_path, refined_candidates)
        render_review(review_path, refined_candidates, None)
    except (OSError, KeyError, TypeError, ValueError) as error:
        print(f"新しい確認画面を作れません: {error}", file=sys.stderr)
        return 1

    print(f"スペース候補: {changed_count}/{len(refined_candidates)}件")
    print(f"確認画面: {review_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
