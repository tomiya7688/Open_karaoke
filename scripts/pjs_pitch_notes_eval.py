"""
PJS参照で、実モデルの音程段(PitchAdapter)と譜面段(VocalEventAdapter→NotesAdapter)を測る手動ツール。

CIでは実行しない(実コーパスが要り、1曲ずつ数十秒〜数分かかる)。歌声はGit管理外のdatasets/に置き、出力JSONもコミットしない。
参照は楽譜(musicxml)の音符を音節の時刻区間(reference.json)へ写したもので、人手で確認した正解ではない。
集計値(曲ごと・中央値)だけを docs/ へ書く。音声・歌詞・個別の音符列は出力しない。
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import statistics
import sys
from pathlib import Path
from threading import Event

from defusedxml import ElementTree

RATE = 48_000
DEFAULT_SONG_COUNT = 5
NOTE_TOLERANCE_MS = 30.0
STEP_SEMITONES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
PITCH_CLASS_KEYS = (
    "pitch_class_median_abs_cents",
    "pitch_class_gross_error_rate",
    "median_signed_offset_semitones",
)
PITCH_KEYS = (
    "voiced_recall",
    "unvoiced_false_positive_rate",
    "median_abs_cents",
    "p95_abs_cents",
    "gross_pitch_error_rate",
    "octave_error_rate",
)
NOTE_KEYS = (
    "pitch_f1",
    "pitch_precision",
    "pitch_recall",
    "mean_abs_onset_error_ms",
    "mean_abs_offset_error_ms",
    "octave_error_rate",
    "reference_count",
    "predicted_count",
    "pitch_class_f1",
)


class EvalError(ValueError):
    """
    {
      責務: [EvalError: 1曲の評価を続けられない理由を表す例外]
      処理: [1: ValueErrorを継承し、呼び出し側で曲単位に記録できるようにする]
      引数: [message: 失敗理由(個人情報・歌詞を含めない)]
      戻り値: [例外インスタンス]
      副作用: [なし]
      エラー: [なし]
      補足: [数字や構造の不一致だけを書く]
    }
    """


def _midi_from_musicxml(musicxml: str) -> list[int]:
    """
    {
      責務: [_midi_from_musicxml: 歌詞を持つ音符のMIDI番号を、出現順に返す]
      処理: [1: 最初のpartを読む, 2: 休符と和音の追加音を除く, 3: 歌詞のある音符のstep/alter/octaveからMIDI番号を求める]
      引数: [musicxml: musicxmlの本文]
      戻り値: [音節1つにつき1つのMIDI番号の列]
      副作用: [なし]
      エラー: [XML不正・音高欠落はEvalError]
      補足: [歌詞のない音符(タイの続きなど)は音節に対応しないため除く]
    }
    """
    try:
        root = ElementTree.fromstring(musicxml.encode("utf-8"))
    except ElementTree.ParseError as error:
        raise EvalError("musicxml is not well-formed") from error
    parts = root.findall("part")
    if not parts:
        raise EvalError("musicxml has no part")
    midis: list[int] = []
    for note in parts[0].iter("note"):
        if note.find("rest") is not None or note.find("chord") is not None:
            continue
        lyric = note.find("lyric/text")
        if lyric is None or not (lyric.text or "").strip():
            continue
        pitch = note.find("pitch")
        if pitch is None:
            raise EvalError("lyric note without pitch")
        step = pitch.findtext("step")
        octave = pitch.findtext("octave")
        alter = pitch.findtext("alter") or "0"
        if step not in STEP_SEMITONES or octave is None:
            raise EvalError("pitch step or octave is invalid")
        midis.append(12 * (int(octave) + 1) + STEP_SEMITONES[step] + int(float(alter)))
    return midis


def _reference_units(song: dict, midis: list[int]) -> list[dict]:
    """
    {
      責務: [_reference_units: 音節区間に音高を付けた参照音符の列を作る]
      処理: [1: 音節数と歌詞付き音符数を照合, 2: 順番に対応させる, 3: 区間とMIDI番号を組にする]
      引数: [song: reference.jsonの1曲分(units を持つ), midis: 歌詞付き音符のMIDI番号列]
      戻り値: [start_sample, end_sample, midi_note を持つ辞書の列]
      副作用: [なし]
      エラー: [件数が合わない曲はEvalError]
      補足: [音節と音符の対応が1対1でない曲は近似せず除外する]
    }
    """
    units = song.get("units")
    if not isinstance(units, list) or len(units) != len(midis):
        raise EvalError("syllable count does not match lyric-bearing notes")
    result = []
    for unit, midi in zip(units, midis, strict=True):
        start = unit["start_sample"]
        end = unit["end_sample"]
        if not (isinstance(start, int) and isinstance(end, int) and 0 <= start < end):
            raise EvalError("unit sample interval is invalid")
        result.append({"start_sample": start, "end_sample": end, "midi_note": midi})
    return result


def _hz(midi: float) -> float:
    """
    {
      責務: [_hz: MIDI番号を周波数(Hz)へ換算する]
      処理: [1: 12平均律で440Hz基準に換算する]
      引数: [midi: MIDI番号]
      戻り値: [周波数(Hz)]
      副作用: [なし]
      エラー: [なし]
      補足: [pitch_evaluatorがHzを受け取るため]
    }
    """
    return 440.0 * 2.0 ** ((midi - 69.0) / 12.0)


def _reference_pitch_frames(
    units: list[dict], frames: list[dict]
) -> list[float | None]:
    """
    {
      責務: [_reference_pitch_frames: 音程段の各フレームに参照のHzを付ける]
      処理: [1: 区間の開始で二分探索, 2: フレーム中心が区間内なら音高を返す, 3: 外なら無声とする]
      引数: [units: 参照音符の列(時刻順), frames: 音程段のフレーム列]
      戻り値: [フレームと同じ長さのHz列(無声はNone)]
      副作用: [なし]
      エラー: [なし]
      補足: [参照の区間は音節の境界で、休符の区間は無声として数える]
    }
    """
    starts = [unit["start_sample"] for unit in units]
    reference: list[float | None] = []
    for frame in frames:
        center = frame["center_sample"]
        index = bisect.bisect_right(starts, center) - 1
        if index >= 0 and center < units[index]["end_sample"]:
            reference.append(_hz(units[index]["midi_note"]))
        else:
            reference.append(None)
    return reference


def _to_float_wav(source: Path, target: Path) -> None:
    """
    {
      責務: [_to_float_wav: 歌声WAVを48kHz・float32・モノラルの作業用WAVへ変換する]
      処理: [1: float32で読む, 2: 2chはチャンネル平均, 3: FLOATのWAVとして書く]
      引数: [source: 元のWAV(PJSは24bit PCM), target: 作業用WAVの出力先]
      戻り値: [なし]
      副作用: [targetを作成する]
      エラー: [読めない・サンプルレート違いはsoundfileの例外]
      補足: [PitchAdapterはFLOAT形式の48kHz WAVを要求する]
    }
    """
    import numpy as np
    import soundfile as sf

    data, rate = sf.read(str(source), dtype="float32", always_2d=True)
    if rate != RATE:
        raise EvalError(f"unexpected sample rate {rate}")
    mono = data.mean(axis=1, dtype=np.float32)
    sf.write(str(target), mono, RATE, subtype="FLOAT")


def _run_models(wav: Path, work: Path) -> tuple[dict, dict]:
    """
    {
      責務: [_run_models: 音程段・音符段の実モデルを順に走らせ、各段の出力を返す]
      処理: [1: 作業場所に分けたAnalysisContextを作る, 2: PitchAdapter, 3: VocalEventAdapter, 4: NotesAdapter, 5: 出力JSONを読む]
      引数: [wav: 48kHz float32の歌声WAV, work: 曲ごとの作業場所(リポジトリ外)]
      戻り値: [(pitch文書, notes文書)]
      副作用: [work配下に中間JSONを書く]
      エラー: [各段のServiceErrorはそのまま送出する]
      補足: [既定オプションのまま走らせ、段の順序は本番の依存関係に従う]
    }
    """
    import json as _json

    from open_karaoke_analysis.adapters import AnalysisContext
    from open_karaoke_analysis.notes import NotesAdapter
    from open_karaoke_analysis.pitch import PitchAdapter
    from open_karaoke_analysis.vocal_events import VocalEventAdapter

    root = work / "root"
    root.mkdir(parents=True, exist_ok=True)

    def context() -> AnalysisContext:
        return AnalysisContext(
            root=root,
            output_prefix="out",
            input_path=wav,
            cancelled=Event(),
            report=lambda _fraction, _stage: None,
        )

    PitchAdapter().analyze(context(), {})
    VocalEventAdapter().analyze(context(), {"pitch_artifact": "out/pitch.json"})
    NotesAdapter().analyze(
        context(),
        {
            "pitch_artifact": "out/pitch.json",
            "vocal_event_artifact": "out/vocal_events.json",
        },
    )
    pitch = _json.loads((root / "out" / "pitch.json").read_text(encoding="utf-8"))
    notes = _json.loads((root / "out" / "notes.json").read_text(encoding="utf-8"))
    return pitch, notes


def _evaluate_song(song: dict, musicxml: str, source_wav: Path, work: Path) -> dict:
    """
    {
      責務: [_evaluate_song: 1曲について音程段と譜面段の指標を求める]
      処理: [1: 楽譜から参照音符を作る, 2: 作業用WAVを作る, 3: 実モデルを走らせる, 4: 指標を計算する]
      引数: [song: reference.jsonの1曲分, musicxml: 同曲の楽譜本文, source_wav: 元の歌声WAV, work: 作業場所]
      戻り値: [pitch指標・notes指標を持つ辞書]
      副作用: [work配下に作業ファイルを書く]
      エラー: [EvalError・モデルの例外はそのまま送出する]
      補足: [指標は観測されたフレーム・音符の集計で、参照の精度は未確認]
    }
    """
    from open_karaoke_analysis.note_evaluator import evaluate_notes
    from open_karaoke_analysis.pitch_evaluator import evaluate

    work.mkdir(parents=True, exist_ok=True)
    units = _reference_units(song, _midi_from_musicxml(musicxml))
    working_wav = work / "vocals_float.wav"
    _to_float_wav(source_wav, working_wav)
    pitch, notes = _run_models(working_wav, work)

    frames = pitch["frames"]
    reference_hz = _reference_pitch_frames(units, frames)
    predicted_hz = [frame["f0_hz"] for frame in frames]
    pitch_metrics = evaluate(reference_hz, predicted_hz)
    pitch_metrics.update(_pitch_class_metrics(reference_hz, predicted_hz))

    tolerance = round(NOTE_TOLERANCE_MS * RATE / 1000)
    notes_metrics = evaluate_notes(units, notes["notes"], tolerance)
    folded_reference = [
        {**unit, "midi_note": 60 + unit["midi_note"] % 12} for unit in units
    ]
    folded_predicted = [
        {**note, "midi_note": 60 + note["midi_note"] % 12} for note in notes["notes"]
    ]
    folded_metrics = evaluate_notes(folded_reference, folded_predicted, tolerance)
    notes_metrics["pitch_class_f1"] = folded_metrics["pitch_f1"]
    return {
        "pitch": {key: pitch_metrics[key] for key in (*PITCH_KEYS, *PITCH_CLASS_KEYS)},
        "notes": {key: notes_metrics[key] for key in NOTE_KEYS},
    }


def _pitch_class_metrics(reference_hz: list, predicted_hz: list) -> dict:
    """
    {
      責務: [_pitch_class_metrics: オクターブを無視した音程誤差と、曲全体の符号つき差の中央値(半音)を返す]
      処理: [1: 両方が有声のフレームを取る, 2: セント差を1200で割った余りから最近の誤差を求める, 3: 誤差の中央値と50セント超の割合を求める, 4: 実音と参照の差の中央値(半音)を移調量として返す]
      引数: [reference_hz: 参照のHz列(無声はNone), predicted_hz: 推定のHz列(無声はNone)]
      戻り値: [pitch_class_median_abs_cents, pitch_class_gross_error_rate, median_signed_offset_semitones を持つ辞書]
      副作用: [なし]
      エラー: [なし（有声の組がなければ値はNone）]
      補足: [符号つき差は参照の楽譜と歌声の音域差の目安で、曲ごとの値は集計JSONにだけ残す]
    }
    """
    pairs = [
        (expected, actual)
        for expected, actual in zip(reference_hz, predicted_hz, strict=True)
        if expected is not None and actual is not None
    ]
    if not pairs:
        return {
            "pitch_class_median_abs_cents": None,
            "pitch_class_gross_error_rate": None,
            "median_signed_offset_semitones": None,
        }
    folded = []
    for expected, actual in pairs:
        cents = 1200.0 * math.log2(actual / expected)
        remainder = cents % 1200.0
        folded.append(min(remainder, 1200.0 - remainder))
    offsets = [12.0 * math.log2(actual / expected) for expected, actual in pairs]
    return {
        "pitch_class_median_abs_cents": statistics.median(folded),
        "pitch_class_gross_error_rate": sum(value > 50.0 for value in folded)
        / len(folded),
        "median_signed_offset_semitones": statistics.median(offsets),
    }


def _median_of(values: list[float | int | None]) -> float | None:
    """
    {
      責務: [_median_of: 欠損を除いた値の中央値を返す]
      処理: [1: Noneを除く, 2: 空なら None, 3: statistics.median を返す]
      引数: [values: 曲ごとの値]
      戻り値: [中央値、有効値がなければNone]
      副作用: [なし]
      エラー: [なし]
      補足: [曲数が偶数なら中央2値の平均]
    }
    """
    usable = [float(value) for value in values if value is not None]
    if not usable or any(not math.isfinite(value) for value in usable):
        return None
    return statistics.median(usable)


def _aggregate(results: dict[str, dict]) -> dict:
    """
    {
      責務: [_aggregate: 曲ごとの指標から全体の中央値を作る]
      処理: [1: 評価済みの曲だけを取り出す, 2: 段ごと・指標ごとに中央値を求める]
      引数: [results: 曲IDから評価結果(成功したものだけ)への辞書]
      戻り値: [段ごとの指標中央値と評価曲数]
      副作用: [なし]
      エラー: [なし]
      補足: [曲IDは公開コーパスの識別子で、歌詞や個別の音符は含めない]
    }
    """
    summary: dict = {"evaluated_songs": len(results)}
    for stage, keys in (
        ("pitch", (*PITCH_KEYS, *PITCH_CLASS_KEYS)),
        ("notes", NOTE_KEYS),
    ):
        summary[stage] = {
            key: _median_of([result[stage][key] for result in results.values()])
            for key in keys
        }
    return summary


def main() -> int:
    """
    {
      責務: [main: 指定した曲を評価し、曲ごとの指標と中央値を出力JSONへ書く]
      処理: [1: 引数を読む, 2: 参照と楽譜を読む, 3: 曲ごとに評価し失敗は理由を記録, 4: 中央値を作って書く]
      引数: [なし（コマンドライン引数: corpus=展開先, reference=参照JSON, output=出力JSON, --work, --songs, --count）]
      戻り値: [0（評価を実行した場合）、入力が不正なら1]
      副作用: [--work配下に作業ファイル、outputにJSONを書く]
      エラー: [入力不正は終了コード1で標準エラーへ理由を出す]
      補足: [既定は参照の先頭から5曲。全97曲の評価は --count で指定する]
    }
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("corpus", type=Path, help="PJS展開先 (PJS_corpus_ver1.1)")
    parser.add_argument("reference", type=Path, help="reference.json")
    parser.add_argument("output", type=Path, help="集計JSON(Git管理外へ)")
    parser.add_argument(
        "--work", type=Path, required=True, help="作業場所(リポジトリ外)"
    )
    parser.add_argument("--songs", help="カンマ区切りの曲ID(例 pjs001,pjs002)")
    parser.add_argument("--count", type=int, default=DEFAULT_SONG_COUNT)
    arguments = parser.parse_args()

    reference = json.loads(arguments.reference.read_text(encoding="utf-8"))
    songs = reference["songs"]
    if arguments.songs:
        song_ids = [item.strip() for item in arguments.songs.split(",") if item.strip()]
    else:
        song_ids = sorted(songs)[: arguments.count]
    missing = [song_id for song_id in song_ids if song_id not in songs]
    if missing:
        print(f"unknown song ids: {missing}", file=sys.stderr)
        return 1

    per_song: dict[str, dict] = {}
    failures: dict[str, str] = {}
    for song_id in song_ids:
        folder = arguments.corpus / song_id
        try:
            musicxml = (folder / f"{song_id}.musicxml").read_text(encoding="utf-8")
            source = folder / f"{song_id}_song.wav"
            per_song[song_id] = _evaluate_song(
                songs[song_id], musicxml, source, arguments.work / song_id
            )
            print(f"{song_id}: ok", flush=True)
        except EvalError as error:
            failures[song_id] = str(error)
            print(f"{song_id}: skipped ({error})", flush=True)
        except Exception as error:  # noqa: BLE001 実モデルの失敗は曲単位で記録し、残りを続ける
            failures[song_id] = f"{type(error).__name__}"
            print(f"{song_id}: failed ({type(error).__name__})", flush=True)

    output = {
        "version": 1,
        "corpus": "PJS ver.1.1 (local, not committed)",
        "note_tolerance_ms": NOTE_TOLERANCE_MS,
        "songs": per_song,
        "failures": failures,
        "median": _aggregate(per_song),
    }
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(
        json.dumps(
            output, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
