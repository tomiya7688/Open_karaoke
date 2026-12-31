//! 本物のffmpeg/ffprobeを使う音声取込(`normalize_audio`)のスモークテスト。
//! ffmpegかffprobeが無い環境では、テストを失敗させずスキップ理由を出力して終える。

use std::{
    ffi::OsStr,
    path::{Path, PathBuf},
    process::{Command, Stdio},
};

use open_karaoke_core::audio_import::{INTERNAL_CHANNELS, normalize_audio, probe_audio};
use open_karaoke_core::song_data::INTERNAL_SAMPLE_RATE;
use tempfile::TempDir;

const FFMPEG: &str = "ffmpeg";
const FFPROBE: &str = "ffprobe";
const INPUT_SAMPLE_RATE: u32 = 44_100;
const INPUT_CHANNELS: u32 = 2;
const INPUT_SECONDS: u32 = 3;

/// {
///   責務: [`tool_available`: 指定のツールが起動できるかを確かめる(存在と実行可否の確認)]
///   処理: [1: `-version`を標準出力・標準エラーを捨てて起動する, 2: 起動に成功し終了コードが0なら真を返す]
///   引数: [`tool`: 実行ファイル名またはパス]
///   戻り値: [起動して成功すれば`true`、無い・実行できない・失敗すれば`false`]
/// }
fn tool_available(tool: &str) -> bool {
    Command::new(tool)
        .arg("-version")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .is_ok_and(|status| status.success())
}

/// {
///   責務: [`skip_reason`: ffmpeg/ffprobeのどちらかが無い時に、スキップ理由を返す]
///   処理: [1: ffmpegを確認する, 2: ffprobeを確認する, 3: 両方あれば`None`、欠けていれば理由文字列を返す]
///   引数: なし
///   戻り値: [スキップする時は理由の`String`、実行できる時は`None`]
/// }
fn skip_reason() -> Option<String> {
    if !tool_available(FFMPEG) {
        return Some(format!(
            "{FFMPEG} が見つからない、または実行できないためスキップ"
        ));
    }
    if !tool_available(FFPROBE) {
        return Some(format!(
            "{FFPROBE} が見つからない、または実行できないためスキップ"
        ));
    }
    None
}

/// {
///   責務: [`generate_sine_wav`: lavfiのsineで3秒・44.1kHz・ステレオの合成音WAVを作る]
///   処理: [1: ffmpegに`sine`フィルタの出力を`-c:a pcm_s16le`のWAVとして書かせる, 2: 終了コードが0か確かめる]
///   引数: [`output`: 作るWAVのパス]
///   戻り値: [成功時は`()`、起動失敗・終了コード非0はパニックする(テストの前提が壊れたことを示す)]
/// }
fn generate_sine_wav(output: &Path) {
    let source =
        format!("sine=frequency=440:duration={INPUT_SECONDS}:sample_rate={INPUT_SAMPLE_RATE}");
    let status = Command::new(FFMPEG)
        .args([
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
        ])
        .arg(source)
        .args(["-ac", &INPUT_CHANNELS.to_string(), "-c:a", "pcm_s16le"])
        .arg(output)
        .status()
        .expect("ffmpeg の起動に失敗");
    assert!(status.success(), "lavfi sine の生成に失敗: {status}");
}

/// {
///   責務: [`normalize_sine_to_internal_format`: 合成音を`normalize_audio`で正規化し、出力の形式とsample数を検査する]
///   処理: [1: 一時ディレクトリに入力WAVを作る, 2: `normalize_audio`で出力WAVへ正規化する, 3: 返却メタデータと出力の再probeを比べる, 4: sample数が期待値(3秒×48kHz)か確かめる]
///   引数: なし(入出力は一時ディレクトリ内に作る)
///   戻り値: なし(検査失敗はパニックで報告する)
/// }
#[test]
fn normalize_sine_to_internal_format() {
    if let Some(reason) = skip_reason() {
        eprintln!("SKIP normalize_sine_to_internal_format: {reason}");
        return;
    }

    let dir = TempDir::new().expect("一時ディレクトリの作成に失敗");
    let input: PathBuf = dir.path().join("sine_44100_stereo.wav");
    let output: PathBuf = dir.path().join("normalized").join("original.wav");
    generate_sine_wav(&input);

    let ffprobe: &OsStr = OsStr::new(FFPROBE);
    let metadata = normalize_audio(FFMPEG, FFPROBE, &input, &output)
        .expect("normalize_audio が本物のffmpegで成功すること");

    // 返却メタデータの形式は内部形式(48kHz・2ch)であること。
    assert_eq!(metadata.sample_rate, INTERNAL_SAMPLE_RATE);
    assert_eq!(metadata.channels, INTERNAL_CHANNELS);

    // 出力ファイルを独立にprobeし、返却メタデータと一致すること。
    let reprobed = probe_audio(ffprobe, &output).expect("出力WAVのprobeに成功すること");
    assert_eq!(reprobed.sample_rate, INTERNAL_SAMPLE_RATE);
    assert_eq!(reprobed.channels, INTERNAL_CHANNELS);
    assert_eq!(reprobed.duration_samples, metadata.duration_samples);

    // 3秒×48kHz = 144000 sample。sample数は整数で期待値と一致すること。
    let expected_samples = u64::from(INTERNAL_SAMPLE_RATE) * u64::from(INPUT_SECONDS);
    assert_eq!(metadata.duration_samples, expected_samples);

    // 正規化WAVのSHA-256が埋まっていること(小文字16進64桁)。
    let sha = metadata
        .audio_sha256
        .as_deref()
        .expect("audio_sha256 が埋まること");
    assert_eq!(sha.len(), 64);
    assert!(
        sha.bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
    );
}
