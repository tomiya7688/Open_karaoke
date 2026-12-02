use std::{
    ffi::OsStr,
    fmt, fs,
    io::{self, Read},
    path::{Path, PathBuf},
    process::{Command, Output, Stdio},
    thread,
    time::Duration,
};

use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::song_data::{INTERNAL_SAMPLE_RATE, SongManifest};

pub const INTERNAL_CHANNELS: u32 = 2;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct NormalizedAudioMetadata {
    pub sample_rate: u32,
    pub channels: u32,
    pub duration_samples: u64,
    /// 正規化WAVファイル全体のSHA-256(小文字16進)。ffprobeの結果からは決まらず、公開前の読み取りで埋める。
    pub audio_sha256: Option<String>,
}

/// 取り込みを受け付ける最大の長さ(48 kHzのsample数)。`analysis.song`の上限(30分)と同じ。
pub const MAX_DURATION_SAMPLES: u64 = 30 * 60 * INTERNAL_SAMPLE_RATE as u64;

#[derive(Debug)]
pub enum AudioImportError {
    Io(io::Error),
    UnsupportedInput(String),
    ToolFailure {
        tool: String,
        stderr: String,
    },
    LicensePolicy(String),
    InvalidProbe(String),
    /// Normalized audio is longer than [`MAX_DURATION_SAMPLES`] (the `analysis.song` limit).
    TooLong {
        duration_samples: u64,
    },
    /// The configured tool could not be started (not installed or not executable).
    ToolUnavailable {
        tool: String,
        error: io::Error,
    },
    Cancelled,
    NonFiniteSamples {
        byte_offset: u64,
    },
}

impl AudioImportError {
    /// {
    ///   責務: [`AudioImportError::code`: Job errorに載せる安定した機械可読コードを返す]
    ///   処理: [1: 各バリアントを対応する固定文字列へ対応付ける]
    ///   引数: [`&self`]
    ///   戻り値: [`audio_*` 形式の静的コード文字列]
    /// }
    #[must_use]
    pub fn code(&self) -> &'static str {
        match self {
            Self::Io(_) => "audio_import_io",
            Self::UnsupportedInput(_) => "audio_unsupported_input",
            Self::ToolFailure { .. } => "audio_tool_failed",
            Self::LicensePolicy(_) => "audio_ffmpeg_license_policy",
            Self::InvalidProbe(_) => "audio_invalid_probe",
            Self::TooLong { .. } => "audio_too_long",
            Self::ToolUnavailable { .. } => "audio_tool_unavailable",
            Self::Cancelled => "audio_import_cancelled",
            Self::NonFiniteSamples { .. } => "audio_non_finite_samples",
        }
    }
}

impl fmt::Display for AudioImportError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(error) => write!(formatter, "I/O error: {error}"),
            Self::UnsupportedInput(extension) => {
                write!(formatter, "unsupported input extension: {extension}")
            }
            Self::ToolFailure { tool, stderr } => {
                write!(formatter, "{tool} failed: {}", stderr.trim())
            }
            Self::LicensePolicy(message) => write!(formatter, "FFmpeg license policy: {message}"),
            Self::InvalidProbe(message) => write!(formatter, "invalid ffprobe output: {message}"),
            Self::TooLong { duration_samples } => write!(
                formatter,
                "normalized audio has {duration_samples} samples (limit {MAX_DURATION_SAMPLES})"
            ),
            Self::ToolUnavailable { tool, error } => {
                write!(
                    formatter,
                    "{tool} could not be started (is it installed?): {error}"
                )
            }
            Self::Cancelled => write!(formatter, "audio import was cancelled"),
            Self::NonFiniteSamples { byte_offset } => write!(
                formatter,
                "normalized audio has a non-finite sample (NaN or infinity) at byte offset {byte_offset} of the sample data"
            ),
        }
    }
}

impl std::error::Error for AudioImportError {}

impl From<io::Error> for AudioImportError {
    fn from(value: io::Error) -> Self {
        Self::Io(value)
    }
}

/// {
///   責務: [`normalize_audio`: 対応入力を内部WAV形式へ正規化する(中断なし)]
///   処理: [1: `normalize_audio_cancellable`を常に未中断で呼ぶ]
///   引数: [`ffmpeg`/`ffprobe`: 実行ファイル, `input`: 入力音声, `output`: 出力WAV]
///   戻り値: [正規化後のメタデータ、入力・配布方針・プロセス・probe・ファイルシステムの失敗は`AudioImportError`]
/// }
///
/// # Errors
/// Returns [`AudioImportError`] when the input, license policy, tool run, probe or filesystem step fails.
pub fn normalize_audio(
    ffmpeg: impl AsRef<OsStr>,
    ffprobe: impl AsRef<OsStr>,
    input: impl AsRef<Path>,
    output: impl AsRef<Path>,
) -> Result<NormalizedAudioMetadata, AudioImportError> {
    normalize_audio_cancellable(ffmpeg, ffprobe, input, output, &|| false)
}

/// {
///   責務: [`normalize_audio_cancellable`: 入力を48kHz WAVへ正規化し、`cancelled`がtrueになったら実行中のツールを止める]
///   処理: [1: 入力拡張子とffmpeg配布形態を検証する, 2: 出力先の親ディレクトリを作る, 3: ffmpegを一時WAVへ実行する, 4: ffprobeで検証する, 5: 一時WAVを出力へ置く]
///   引数: [`ffmpeg`/`ffprobe`: 実行ファイル, `input`: 入力音声, `output`: 出力WAV, `cancelled`: 中断判定]
///   戻り値: [正規化後の音声メタデータ、失敗・中断時は`AudioImportError`]
/// }
///
/// # Errors
/// Returns [`AudioImportError::Cancelled`] after cancellation, otherwise as [`normalize_audio`].
pub fn normalize_audio_cancellable(
    ffmpeg: impl AsRef<OsStr>,
    ffprobe: impl AsRef<OsStr>,
    input: impl AsRef<Path>,
    output: impl AsRef<Path>,
    cancelled: &dyn Fn() -> bool,
) -> Result<NormalizedAudioMetadata, AudioImportError> {
    let input = input.as_ref();
    let output = output.as_ref();

    ensure_supported_input(input)?;
    verify_ffmpeg_distribution_cancellable(ffmpeg.as_ref(), cancelled)?;

    if let Some(parent) = output.parent() {
        fs::create_dir_all(parent)?;
    }

    let temporary = temporary_wav_path(output);
    let args = ffmpeg_arguments(input, &temporary);
    let mut command = Command::new(ffmpeg.as_ref());
    command.args(&args);
    let result = run_cancellable("ffmpeg", command, cancelled)?;
    ensure_success("ffmpeg", &result)?;
    if cancelled() {
        return Err(AudioImportError::Cancelled);
    }

    let metadata = probe_audio_cancellable(ffprobe.as_ref(), &temporary, cancelled)?;
    if metadata.duration_samples > MAX_DURATION_SAMPLES {
        return Err(AudioImportError::TooLong {
            duration_samples: metadata.duration_samples,
        });
    }
    if metadata.sample_rate != INTERNAL_SAMPLE_RATE {
        return Err(AudioImportError::InvalidProbe(format!(
            "expected sample rate {INTERNAL_SAMPLE_RATE}, got {}",
            metadata.sample_rate
        )));
    }
    if metadata.channels != INTERNAL_CHANNELS {
        return Err(AudioImportError::InvalidProbe(format!(
            "expected {INTERNAL_CHANNELS} channels, got {}",
            metadata.channels
        )));
    }

    let mut metadata = metadata;
    metadata.audio_sha256 = Some(scan_normalized_wav(&temporary, cancelled)?);

    if output.exists() {
        fs::remove_file(output)?;
    }
    fs::rename(temporary, output)?;

    Ok(metadata)
}

/// {
///   責務: [`HashingReader`: 読んだバイトを全てSHA-256へ流しながら中継する(ファイル全体のhashを1回の読み取りで得るため)]
///   フィールド: [inner: 読み取り元, hasher: 読んだバイトのSHA-256]
/// }
struct HashingReader<R> {
    inner: R,
    hasher: Sha256,
}

impl<R: io::Read> io::Read for HashingReader<R> {
    /// {
    ///   責務: [`HashingReader::read`: 読み取り元から読み、読めたバイトをhashへ加える]
    ///   処理: [1: 読み取り元から読む, 2: 読めた範囲をhashへ加える]
    ///   引数: [`buffer`: 読み込み先]
    ///   戻り値: [読めたバイト数]
    /// }
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        let read = self.inner.read(buffer)?;
        self.hasher.update(&buffer[..read]);
        Ok(read)
    }
}

/// {
///   責務: [`scan_normalized_wav`: 正規化したWAV(32bit float)をストリームで1回だけ読み、サンプルにNaN・無限大が無いことを確かめ、ファイル全体のSHA-256を返す]
///   処理: [1: RIFFヘッダを確認する, 2: チャンクを順に読み`data`まで進む(他チャンクも読み捨ててhashへ含める), 3: 64KiBずつ読んでf32が有限か調べる, 4: 末尾の残りも読んでhashへ含める, 5: 読むたびに中断判定を見る]
///   引数: [`path`: 正規化したWAV, `cancelled`: 中断判定]
///   戻り値: [全て有限ならファイル全体のSHA-256(小文字16進)、非有限は`NonFiniteSamples`、形式不正は`InvalidProbe`、中断は`Cancelled`]
/// }
fn scan_normalized_wav(
    path: &Path,
    cancelled: &dyn Fn() -> bool,
) -> Result<String, AudioImportError> {
    use std::io::Read;
    let mut file = HashingReader {
        inner: io::BufReader::new(fs::File::open(path)?),
        hasher: Sha256::new(),
    };
    let mut header = [0_u8; 12];
    file.read_exact(&mut header)?;
    if &header[0..4] != b"RIFF" || &header[8..12] != b"WAVE" {
        return Err(AudioImportError::InvalidProbe(
            "not a RIFF/WAVE file".to_owned(),
        ));
    }
    // dataチャンクまで進む。チャンクは偶数境界へ詰められる。
    let data_len = loop {
        let mut chunk = [0_u8; 8];
        file.read_exact(&mut chunk)
            .map_err(|_| AudioImportError::InvalidProbe("WAV has no data chunk".to_owned()))?;
        let size = u64::from(u32::from_le_bytes([chunk[4], chunk[5], chunk[6], chunk[7]]));
        if &chunk[0..4] == b"data" {
            if size % 4 != 0 {
                return Err(AudioImportError::InvalidProbe(
                    "WAV data size is not a multiple of the sample width".to_owned(),
                ));
            }
            break size;
        }
        // 読み飛ばすチャンクもhashへ含めるため、seekせず読み捨てる。
        let skip = size + (size & 1);
        let copied = io::copy(&mut (&mut file).take(skip), &mut io::sink())?;
        if copied != skip {
            return Err(AudioImportError::InvalidProbe(
                "WAV chunk is shorter than its header says".to_owned(),
            ));
        }
    };
    let mut remaining = data_len;
    let mut offset = 0_u64;
    let mut buffer = vec![0_u8; 64 * 1024];
    // 読み取りが4バイト境界で切れても、次の読み取りへ端数を持ち越す。
    let mut filled = 0_usize;
    while remaining > 0 {
        if cancelled() {
            return Err(AudioImportError::Cancelled);
        }
        let room = buffer.len() - filled;
        let want = usize::try_from(remaining.min(room as u64)).unwrap_or(room);
        // ヘッダの長さより短い(切り詰められた)ファイルは不正として拒否する。
        let read = file.read(&mut buffer[filled..filled + want])?;
        if read == 0 {
            return Err(AudioImportError::InvalidProbe(
                "WAV data is shorter than its header says".to_owned(),
            ));
        }
        remaining -= read as u64;
        filled += read;
        let (samples, _) = buffer[..filled].as_chunks::<4>();
        for (index, sample) in samples.iter().enumerate() {
            if !f32::from_le_bytes(*sample).is_finite() {
                return Err(AudioImportError::NonFiniteSamples {
                    byte_offset: offset + (index as u64) * 4,
                });
            }
        }
        let used = samples.len() * 4;
        offset += used as u64;
        buffer.copy_within(used..filled, 0);
        filled -= used;
    }
    // dataより後ろのバイトもファイルの一部なので、hashへ含める。
    loop {
        if cancelled() {
            return Err(AudioImportError::Cancelled);
        }
        if file.read(&mut buffer)? == 0 {
            break;
        }
    }
    Ok(format!("{:x}", file.hasher.finalize()))
}

pub fn apply_metadata(
    manifest: &mut SongManifest,
    relative_output_path: impl Into<String>,
    metadata: &NormalizedAudioMetadata,
) {
    manifest.sample_rate = metadata.sample_rate;
    manifest.duration_samples = metadata.duration_samples;
    manifest.files.original = relative_output_path.into();
}

/// Inspect the configured `FFmpeg` executable.
///
/// # Errors
/// Returns process failures or violations of the selected distribution policy.
pub fn verify_ffmpeg_distribution(ffmpeg: &OsStr) -> Result<(), AudioImportError> {
    verify_ffmpeg_distribution_cancellable(ffmpeg, &|| false)
}

/// {
///   責務: [`verify_ffmpeg_distribution_cancellable`: `ffmpeg -buildconf`でLGPL配布方針を検査し、`cancelled`がtrueになったら止める]
///   処理: [1: `-buildconf`を中断判定付きで実行する, 2: 失敗なら`ToolFailure`, 3: 出力のビルド設定を検査する]
///   引数: [`ffmpeg`: 実行ファイル, `cancelled`: 中断判定]
///   戻り値: [方針に合えば`Ok(())`、中断・失敗・方針違反は`AudioImportError`]
/// }
///
/// # Errors
/// Returns [`AudioImportError::Cancelled`] after cancellation, otherwise as [`verify_ffmpeg_distribution`].
pub fn verify_ffmpeg_distribution_cancellable(
    ffmpeg: &OsStr,
    cancelled: &dyn Fn() -> bool,
) -> Result<(), AudioImportError> {
    let mut command = Command::new(ffmpeg);
    command.arg("-buildconf");
    let result = run_cancellable("ffmpeg", command, cancelled)?;
    ensure_success("ffmpeg -buildconf", &result)?;
    let text = format!(
        "{}\n{}",
        String::from_utf8_lossy(&result.stdout),
        String::from_utf8_lossy(&result.stderr)
    );
    validate_ffmpeg_build_configuration(&text)
}

/// Validate the selected `FFmpeg` build policy.
///
/// # Errors
/// Rejects GPL-enabled and nonfree-enabled configurations under this policy.
pub fn validate_ffmpeg_build_configuration(configuration: &str) -> Result<(), AudioImportError> {
    let lowered = configuration.to_ascii_lowercase();

    if lowered.contains("--enable-nonfree") {
        return Err(AudioImportError::LicensePolicy(
            "--enable-nonfree builds are not redistributable".to_owned(),
        ));
    }
    if lowered.contains("--enable-gpl") {
        return Err(AudioImportError::LicensePolicy(
            "--enable-gpl builds are outside the selected LGPL distribution policy".to_owned(),
        ));
    }

    Ok(())
}

#[must_use]
pub fn ffmpeg_arguments(input: &Path, output: &Path) -> Vec<String> {
    vec![
        "-nostdin".to_owned(),
        "-hide_banner".to_owned(),
        "-loglevel".to_owned(),
        "error".to_owned(),
        "-y".to_owned(),
        "-i".to_owned(),
        input.to_string_lossy().into_owned(),
        "-map".to_owned(),
        "0:a:0".to_owned(),
        "-vn".to_owned(),
        "-ar".to_owned(),
        INTERNAL_SAMPLE_RATE.to_string(),
        "-ac".to_owned(),
        INTERNAL_CHANNELS.to_string(),
        "-c:a".to_owned(),
        "pcm_f32le".to_owned(),
        "-map_metadata".to_owned(),
        "-1".to_owned(),
        "-fflags".to_owned(),
        "+bitexact".to_owned(),
        "-flags:a".to_owned(),
        "+bitexact".to_owned(),
        // 上限を1秒超えた所で書込みを止め、長時間音源でディスクを使い切らない(超過は後段で拒否)。
        "-t".to_owned(),
        (MAX_DURATION_SAMPLES / u64::from(INTERNAL_SAMPLE_RATE) + 1).to_string(),
        output.to_string_lossy().into_owned(),
    ]
}

/// Probe audio stream metadata.
///
/// # Errors
/// Returns process failures or invalid probe output.
pub fn probe_audio(
    ffprobe: &OsStr,
    input: &Path,
) -> Result<NormalizedAudioMetadata, AudioImportError> {
    probe_audio_cancellable(ffprobe, input, &|| false)
}

/// {
///   責務: [`probe_audio_cancellable`: ffprobeで正規化WAVのsample rate・チャンネル数・sample数を読み、`cancelled`がtrueになったら止める]
///   処理: [1: ffprobeを中断判定付きで実行する, 2: 失敗なら`ToolFailure`, 3: JSONを解析する]
///   引数: [`ffprobe`: 実行ファイル, `input`: 検査するWAV, `cancelled`: 中断判定]
///   戻り値: [音声メタデータ、中断・失敗・解析不能は`AudioImportError`]
/// }
///
/// # Errors
/// Returns [`AudioImportError::Cancelled`] after cancellation, otherwise as [`probe_audio`].
pub fn probe_audio_cancellable(
    ffprobe: &OsStr,
    input: &Path,
    cancelled: &dyn Fn() -> bool,
) -> Result<NormalizedAudioMetadata, AudioImportError> {
    let mut command = Command::new(ffprobe);
    command
        .args([
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=sample_rate,channels,duration_ts",
            "-of",
            "json",
        ])
        .arg(input);
    let result = run_cancellable("ffprobe", command, cancelled)?;

    ensure_success("ffprobe", &result)?;
    parse_probe_json(&result.stdout)
}

/// Decode required integer stream metadata.
///
/// # Errors
/// Rejects malformed JSON, missing fields and out-of-range integer values.
pub fn parse_probe_json(bytes: &[u8]) -> Result<NormalizedAudioMetadata, AudioImportError> {
    let value: Value = serde_json::from_slice(bytes)
        .map_err(|error| AudioImportError::InvalidProbe(error.to_string()))?;
    let stream = value
        .get("streams")
        .and_then(Value::as_array)
        .and_then(|streams| streams.first())
        .ok_or_else(|| AudioImportError::InvalidProbe("missing audio stream".to_owned()))?;

    let sample_rate = parse_u64_field(stream, "sample_rate")?;
    let channels = parse_u64_field(stream, "channels")?;
    let duration_samples = parse_u64_field(stream, "duration_ts")?;

    let sample_rate = u32::try_from(sample_rate)
        .map_err(|_| AudioImportError::InvalidProbe("sample_rate does not fit u32".to_owned()))?;
    let channels = u32::try_from(channels)
        .map_err(|_| AudioImportError::InvalidProbe("channels does not fit u32".to_owned()))?;

    Ok(NormalizedAudioMetadata {
        sample_rate,
        channels,
        duration_samples,
        audio_sha256: None,
    })
}

fn parse_u64_field(value: &Value, field: &str) -> Result<u64, AudioImportError> {
    let field_value = value
        .get(field)
        .ok_or_else(|| AudioImportError::InvalidProbe(format!("missing {field}")))?;

    if let Some(number) = field_value.as_u64() {
        return Ok(number);
    }

    if let Some(text) = field_value.as_str() {
        return text
            .parse::<u64>()
            .map_err(|_| AudioImportError::InvalidProbe(format!("invalid {field}: {text}")));
    }

    Err(AudioImportError::InvalidProbe(format!(
        "{field} must be an integer or integer string"
    )))
}

/// {
///   責務: [`ensure_supported_input`: 入力拡張子が対応形式(wav/aac/mp3/mp4)か確認する]
///   処理: [1: 拡張子を小文字化する, 2: 対応形式なら成功、それ以外は`UnsupportedInput`]
///   引数: [`path`: 検査する入力パス]
///   戻り値: [対応形式なら`Ok(())`、非対応なら`UnsupportedInput`]
/// }
pub(crate) fn ensure_supported_input(path: &Path) -> Result<(), AudioImportError> {
    let extension = path
        .extension()
        .and_then(OsStr::to_str)
        .unwrap_or_default()
        .to_ascii_lowercase();

    if matches!(extension.as_str(), "wav" | "aac" | "mp3" | "mp4") {
        Ok(())
    } else {
        Err(AudioImportError::UnsupportedInput(extension))
    }
}

/// {
///   責務: [`ensure_success`: 外部ツールの終了状態が成功か確認する]
///   処理: [1: 成功なら`Ok`, 2: 失敗ならstderrを含む`ToolFailure`]
///   引数: [`tool`: ツール名, `output`: 実行結果]
///   戻り値: [成功なら`Ok(())`、失敗は`ToolFailure`]
/// }
fn ensure_success(tool: &str, output: &Output) -> Result<(), AudioImportError> {
    if output.status.success() {
        Ok(())
    } else {
        Err(AudioImportError::ToolFailure {
            tool: tool.to_owned(),
            stderr: String::from_utf8_lossy(&output.stderr).into_owned(),
        })
    }
}

/// {
///   責務: [`run_cancellable`: 外部ツールをパイプを排出しながら完了まで実行し、`cancelled`で強制終了する]
///   処理: [1: stdin無し・stdout/stderrをpipeにして起動する, 2: 各pipeを別スレッドで排出する, 3: 20ms間隔で終了を待ち、中断なら`kill`して`Cancelled`を返す, 4: 出力を集めて返す]
///   引数: [`tool`: エラー表示用のツール名, `command`: 実行するコマンド, `cancelled`: 中断判定]
///   戻り値: [終了状態と出力を持つ`Output`、起動不能は`ToolUnavailable`、中断は`Cancelled`]
/// }
fn run_cancellable(
    tool: &str,
    mut command: Command,
    cancelled: &dyn Fn() -> bool,
) -> Result<Output, AudioImportError> {
    let mut child = command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|error| AudioImportError::ToolUnavailable {
            tool: tool.to_owned(),
            error,
        })?;
    let stdout = child.stdout.take().map(drain);
    let stderr = child.stderr.take().map(drain);
    let status = loop {
        if let Some(status) = child.try_wait()? {
            break status;
        }
        if cancelled() {
            let _ = child.kill();
            let _ = child.wait();
            return Err(AudioImportError::Cancelled);
        }
        thread::sleep(Duration::from_millis(20));
    };
    let collect = |pipe: Option<thread::JoinHandle<Vec<u8>>>| {
        pipe.and_then(|handle| handle.join().ok())
            .unwrap_or_default()
    };
    Ok(Output {
        status,
        stdout: collect(stdout),
        stderr: collect(stderr),
    })
}

/// 外部ツールの標準出力/標準エラーとして保持する最大バイト数。
const MAX_CAPTURED_OUTPUT: usize = 1 << 20;

/// {
///   責務: [`drain`: パイプを別スレッドで末尾まで読み切り、詰まりを防ぐ]
///   処理: [1: スレッドを起動する, 2: 末尾まで読み、先頭`MAX_CAPTURED_OUTPUT`バイトだけ保持して残りは読み捨てる(読取エラーは無視する)]
///   引数: [`pipe`: 読み取るパイプ]
///   戻り値: [読み取ったバイト列を返す`JoinHandle`]
/// }
fn drain(mut pipe: impl Read + Send + 'static) -> thread::JoinHandle<Vec<u8>> {
    thread::spawn(move || {
        // 診断に必要な先頭だけを保持し、残りは読み捨てる(大量出力でメモリを使い切らない)。
        let mut bytes = Vec::new();
        let mut chunk = [0_u8; 8192];
        while let Ok(read) = pipe.read(&mut chunk) {
            if read == 0 {
                break;
            }
            let room = MAX_CAPTURED_OUTPUT.saturating_sub(bytes.len());
            bytes.extend_from_slice(&chunk[..read.min(room)]);
        }
        bytes
    })
}

/// {
///   責務: [`temporary_wav_path`: 最終出力と同じ場所の一時WAVパスを作る]
///   処理: [1: 出力のファイル名を得る(無ければ`normalized.wav`), 2: `.tmp.wav`を付けた同階層パスにする]
///   引数: [`output`: 最終出力パス]
///   戻り値: [一時WAVのパス]
/// }
fn temporary_wav_path(output: &Path) -> PathBuf {
    let file_name = output
        .file_name()
        .and_then(OsStr::to_str)
        .unwrap_or("normalized.wav");
    output.with_file_name(format!("{file_name}.tmp.wav"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::song_data::{CURRENT_FORMAT_VERSION, SongFiles};

    /// {
    ///   責務: [`drain_keeps_only_the_capped_prefix`: 大量出力でも保持量が上限で止まり、全体は読み切ることを確かめる]
    ///   処理: [1: 上限の2倍超のバイト列を`drain`に読ませる, 2: 保持量が上限と一致することを確認する]
    ///   引数: []
    ///   戻り値: []
    /// }
    #[test]
    fn drain_keeps_only_the_capped_prefix() {
        let data = vec![b'x'; MAX_CAPTURED_OUTPUT * 2 + 5];
        let kept = drain(std::io::Cursor::new(data)).join().unwrap();
        assert_eq!(kept.len(), MAX_CAPTURED_OUTPUT);
    }

    /// {
    ///   責務: [`missing_tool_and_cancelled_tool_have_distinct_codes`: 不在ツールと中断ツールが別のエラーコードになることを検証する]
    ///   処理: [1: 存在しないコマンドで`audio_tool_unavailable`を確認する, 2: 長時間コマンドを100ms後に中断し`audio_import_cancelled`と10秒未満の終了を確認する]
    ///   引数: [[]]
    ///   戻り値: [[]]
    /// }
    #[test]
    fn missing_tool_and_cancelled_tool_have_distinct_codes() {
        let missing = run_cancellable(
            "ffmpeg",
            Command::new("open-karaoke-missing-tool-for-test"),
            &|| false,
        )
        .unwrap_err();
        assert_eq!(missing.code(), "audio_tool_unavailable");
        let long = if cfg!(windows) {
            let mut command = Command::new("ping");
            command.args(["-n", "30", "127.0.0.1"]);
            command
        } else {
            let mut command = Command::new("sleep");
            command.arg("30");
            command
        };
        let started = std::time::Instant::now();
        let cancelled = run_cancellable("ffmpeg", long, &|| {
            started.elapsed() > Duration::from_millis(100)
        })
        .unwrap_err();
        assert_eq!(cancelled.code(), "audio_import_cancelled");
        assert!(started.elapsed() < Duration::from_secs(10));
    }

    /// {
    ///   責務: [`finite_sample_check_accepts_finite_and_rejects_nan_and_infinity`: 有限なWAVは通り、NaN・無限大は位置付きで拒否されることを検証する]
    ///   処理: [1: LISTチャンク付きのWAVを作る, 2: 有限なら成功, 3: NaN・無限大・負の無限大で`audio_non_finite_samples`, 4: dataの無いWAVは`InvalidProbe`, 5: 中断で`Cancelled`]
    ///   引数: []
    ///   戻り値: []
    /// }
    #[test]
    #[allow(clippy::cast_possible_truncation)]
    fn finite_sample_check_accepts_finite_and_rejects_nan_and_infinity() {
        /// {
        ///   責務: [`wav`: 試験用に、奇数長のLISTチャンク付きのWAVバイト列を作る]
        ///   処理: [1: LISTチャンクを詰め付きで書く, 2: `with_data`ならdataチャンクにサンプルを書く, 3: RIFFサイズを付ける]
        ///   引数: [`samples`: f32サンプル, `with_data`: dataチャンクを含めるか]
        ///   戻り値: [WAVのバイト列]
        /// }
        fn wav(samples: &[f32], with_data: bool) -> Vec<u8> {
            let mut body = b"WAVE".to_vec();
            // 奇数長のチャンクは1バイト詰められる。
            body.extend_from_slice(b"LIST");
            body.extend_from_slice(&3_u32.to_le_bytes());
            body.extend_from_slice(&[1, 2, 3, 0]);
            if with_data {
                body.extend_from_slice(b"data");
                body.extend_from_slice(&((samples.len() * 4) as u32).to_le_bytes());
                for sample in samples {
                    body.extend_from_slice(&sample.to_le_bytes());
                }
            }
            let mut out = b"RIFF".to_vec();
            out.extend_from_slice(&(body.len() as u32).to_le_bytes());
            out.extend(body);
            out
        }
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("a.wav");
        let check = |bytes: Vec<u8>, cancelled: bool| {
            fs::write(&path, bytes).unwrap();
            scan_normalized_wav(&path, &|| cancelled)
        };
        // 有限なら、ファイル全体(LISTと末尾の余りを含む)のSHA-256が返る。
        let mut good = wav(&[0.0, -1.0, 0.5, f32::MAX], true);
        good.extend_from_slice(b"tail");
        let expected = format!("{:x}", Sha256::digest(&good));
        assert_eq!(check(good, false).unwrap(), expected);
        for bad in [f32::NAN, f32::INFINITY, f32::NEG_INFINITY] {
            let error = check(wav(&[0.0, 0.25, bad], true), false).unwrap_err();
            assert_eq!(error.code(), "audio_non_finite_samples");
            assert!(matches!(
                error,
                AudioImportError::NonFiniteSamples { byte_offset: 8 }
            ));
        }
        // 読み取りの境界(64KiB)をまたいだ先の非有限値も、位置付きで見つかる。
        let mut long = vec![0.5_f32; 20_000];
        long[17_000] = f32::NAN;
        assert!(matches!(
            check(wav(&long, true), false).unwrap_err(),
            AudioImportError::NonFiniteSamples {
                byte_offset: 68_000
            }
        ));
        assert_eq!(
            check(wav(&[], false), false).unwrap_err().code(),
            "audio_invalid_probe"
        );
        // dataサイズが4の倍数でない・切り詰められたWAVは不正として拒否する。
        let mut odd = wav(&[0.0, 0.0], true);
        odd.truncate(odd.len() - 2);
        assert_eq!(check(odd, false).unwrap_err().code(), "audio_invalid_probe");
        let mut ragged = wav(&[0.0], true);
        let size_at = ragged.len() - 8;
        ragged[size_at..size_at + 4].copy_from_slice(&3_u32.to_le_bytes());
        assert_eq!(
            check(ragged, false).unwrap_err().code(),
            "audio_invalid_probe"
        );
        assert_eq!(
            check(wav(&[0.0], true), true).unwrap_err().code(),
            "audio_import_cancelled"
        );
    }

    #[test]
    fn command_normalizes_to_internal_pcm_format() {
        let args = ffmpeg_arguments(Path::new("input.mp4"), Path::new("output.wav"));
        assert!(args.windows(2).any(|pair| pair == ["-ar", "48000"]));
        assert!(args.windows(2).any(|pair| pair == ["-ac", "2"]));
        assert!(args.windows(2).any(|pair| pair == ["-c:a", "pcm_f32le"]));
        assert!(args.windows(2).any(|pair| pair == ["-map", "0:a:0"]));
        assert!(args.windows(2).any(|pair| pair == ["-map_metadata", "-1"]));
        assert!(args.windows(2).any(|pair| pair == ["-t", "1801"]));
    }

    #[test]
    fn supported_format_matrix_matches_requirements() {
        for name in ["fixture.wav", "fixture.aac", "fixture.mp3", "fixture.mp4"] {
            assert!(ensure_supported_input(Path::new(name)).is_ok(), "{name}");
        }
        assert!(ensure_supported_input(Path::new("fixture.flac")).is_err());
    }

    #[test]
    fn probe_parser_uses_exact_duration_samples() {
        let metadata = parse_probe_json(
            br#"{
                "streams": [{
                    "sample_rate": "48000",
                    "channels": 2,
                    "duration_ts": 96001
                }]
            }"#,
        )
        .unwrap();

        assert_eq!(
            metadata,
            NormalizedAudioMetadata {
                sample_rate: 48_000,
                channels: 2,
                duration_samples: 96_001,
                audio_sha256: None,
            }
        );
    }

    #[test]
    fn malformed_probe_output_is_rejected() {
        assert!(parse_probe_json(br#"{"streams":[]}"#).is_err());
        assert!(parse_probe_json(b"not-json").is_err());
    }

    #[test]
    fn gpl_and_nonfree_builds_are_rejected() {
        assert!(validate_ffmpeg_build_configuration("configuration: --enable-gpl").is_err());
        assert!(validate_ffmpeg_build_configuration("configuration: --enable-nonfree").is_err());
        assert!(
            validate_ffmpeg_build_configuration("configuration: --disable-gpl --disable-nonfree")
                .is_ok()
        );
    }

    #[test]
    fn metadata_updates_song_duration_and_original_path() {
        let mut manifest = SongManifest {
            format_version: CURRENT_FORMAT_VERSION,
            song_id: "song".to_owned(),
            title: "Song".to_owned(),
            artist: None,
            sample_rate: 48_000,
            duration_samples: 0,
            analysis_version: 1,
            files: SongFiles::default(),
            artifacts: std::collections::BTreeMap::new(),
        };
        let metadata = NormalizedAudioMetadata {
            sample_rate: 48_000,
            channels: 2,
            duration_samples: 123_456,
            audio_sha256: None,
        };

        apply_metadata(&mut manifest, "audio/original_48k.wav", &metadata);

        assert_eq!(manifest.duration_samples, 123_456);
        assert_eq!(manifest.files.original, "audio/original_48k.wav");
    }
}
