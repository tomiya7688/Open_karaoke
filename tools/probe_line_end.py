"""Issue #228 測定用: 行末の文字が区間末まで張り付く原因を、末尾フレームの確率で確かめる（クラウド用・測定専用）。

使い方: python3 tools/probe_line_end.py <音声ファイル> <歌詞の行テキスト> [--tail 40] [--root <成果物ルート>] [--device cpu]
"""

import argparse
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python" / "src"))

from open_karaoke_analysis.adapters import AnalysisContext
from open_karaoke_analysis.alignment import segment_emissions, token_char
from open_karaoke_analysis.alignment_backend import JapaneseCtcBackend
from open_karaoke_analysis.alignment_text import normalized_chars
from open_karaoke_analysis.ctc_alignment import align_tokens

# 測定対象の音声は 48 kHz（segment_emissions の前提）。
TARGET_RATE = 48_000


def tail_rows(
    values, token_id: int, blank_id: int, tail: int
) -> tuple[list[dict], int]:
    """
    {
      責務: [tail_rows: 末尾tailフレームごとに、最後の文字と空白の対数確率を比べる]
      処理: [
        1: 末尾tailフレームを切り出す,
        2: 各フレームで log p(文字) と log p(blank) を取る,
        3: 文字の対数確率が大きいフレームを優勢として数える
      ]
      引数: [values: フレーム×ラベルの正規化log確率, token_id: 最後の文字のラベル番号, blank_id: 空白のラベル番号, tail: 見る末尾フレーム数]
      戻り値: [(フレームごとの行 [{frame, log_char, log_blank, char_wins}], 優勢フレーム数)]
      補足: [align_tokensの終了状態の選択(previous[-1] >= previous[-2])とは別の、フレーム単位の比較]
    }
    """
    frames = values.shape[0]
    start = max(0, frames - tail)
    rows = []
    for frame in range(start, frames):
        log_char = float(values[frame, token_id])
        log_blank = float(values[frame, blank_id])
        rows.append(
            {
                "frame": frame,
                "log_char": log_char,
                "log_blank": log_blank,
                "char_wins": log_char > log_blank,
            }
        )
    wins = sum(1 for row in rows if row["char_wins"])
    return rows, wins


def load_mono_48k(path: Path):
    """
    {
      責務: [load_mono_48k: 音声ファイルを48 kHzのモノ信号にする]
      処理: [
        1: soundfileで読む,
        2: ステレオを平均してモノ化,
        3: 48 kHzでなければscipyで48 kHzへ変換
      ]
      引数: [path: 音声ファイルのパス]
      戻り値: [48 kHzのモノ信号 (float32 numpy配列)]
      エラー: [ImportError: soundfile/scipy が無い場合はそのまま送出]
    }
    """
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly

    data, rate = sf.read(str(path), dtype="float32", always_2d=True)
    mono = data.mean(axis=1)
    if rate != TARGET_RATE:
        from math import gcd

        divisor = gcd(TARGET_RATE, int(rate))
        mono = resample_poly(mono, TARGET_RATE // divisor, int(rate) // divisor)
    return np.asarray(mono, dtype=np.float32)


def main(argv: list[str] | None = None) -> int:
    """
    {
      責務: [main: 音声と行テキストから末尾フレームの確率表と優勢フレーム数を表示する]
      処理: [
        1: 成果物ルートのCTCモデルを準備する（ダウンロードは許可しない）,
        2: 音声をCTC emissionにする（segment_emissionsを使用）,
        3: 行テキストを語彙のtokenにし、align_tokensで最後の文字の区間を求める,
        4: 末尾フレームの表と優勢フレーム数を出す
      ]
      引数: [argv: コマンドライン引数（省略時はsys.argv）]
      戻り値: [終了コード。0は正常、1は整列不能]
      副作用: [標準出力へ表を書く。モデル成果物を読むが書き換えない]
      エラー: [モデルや依存が無い場合はServiceErrorを送出する]
    }
    """
    parser = argparse.ArgumentParser(description="Issue #228 行末の確率を測る")
    parser.add_argument("audio", type=Path, help="行を含む音声ファイル")
    parser.add_argument("line", help="歌詞の行テキスト")
    parser.add_argument("--tail", type=int, default=40, help="末尾フレーム数（既定40）")
    parser.add_argument("--root", type=Path, default=ROOT, help="モデル成果物のルート")
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    args = parser.parse_args(argv)

    context = AnalysisContext(
        root=args.root,
        output_prefix="probe_line_end",
        input_path=args.audio,
        cancelled=threading.Event(),
        report=lambda _progress, _label: None,
    )
    backend = JapaneseCtcBackend()
    backend.prepare(context, {"device": args.device, "allow_model_download": False})

    mono = load_mono_48k(args.audio)
    emissions = segment_emissions(backend, mono)
    blank_id = backend.blank_id

    chars = [item["char"] for item in normalized_chars(args.line)]
    if not chars:
        print("歌詞に整列できる文字がありません")
        return 1
    tokens = []
    for char in chars:
        resolved = token_char(char, backend.vocabulary, False)
        if resolved is None:
            print(f"語彙外の文字があります: {char}")
            return 1
        tokens.append(backend.vocabulary[resolved[0]])

    spans = align_tokens(emissions, tokens, blank_id, context_checkpoint)
    if spans is None:
        print("CTC経路がありません（no_ctc_path）")
        return 1
    last = spans[-1]
    print(
        f"frames={len(emissions)} 最後の文字={chars[-1]!r} "
        f"区間=[{last.start_frame}, {last.end_frame})"
    )

    rows, wins = tail_rows(emissions, tokens[-1], blank_id, args.tail)
    print("frame\tlog_p(char)\tlog_p(blank)\tchar_wins")
    for row in rows:
        print(
            f"{row['frame']}\t{row['log_char']:.4f}\t{row['log_blank']:.4f}\t{row['char_wins']}"
        )
    print(f"優勢フレーム数(char_wins)={wins} / 末尾{len(rows)}フレーム")
    return 0


def context_checkpoint() -> None:
    """
    {
      責務: [context_checkpoint: align_tokensへ渡す中断確認。測定では中断しない]
      処理: [何もしない]
      引数: [なし]
      戻り値: [なし]
    }
    """
    return


if __name__ == "__main__":
    raise SystemExit(main())
