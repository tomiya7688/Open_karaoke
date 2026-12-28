//! Microphone input level (RMS and peak) as pure sample measurement.
//!
//! The functions here only read a borrowed sample block and return numbers. They do not
//! allocate, lock, log or touch devices, so they can be used from an audio callback or
//! from a UI meter. Device wiring and display are not part of this module.

/// {
///   責務: [`LevelReading`: 1ブロックのマイク入力の音量。RMSとピークを持つ]
///   フィールド: [
///     `rms`: 二乗平均平方根(0以上)。空のブロックは0,
///     `peak`: 絶対値の最大(0以上)。空のブロックは0
///   ]
/// }
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct LevelReading {
    pub rms: f32,
    pub peak: f32,
}

/// {
///   責務: [`LevelError`: 音量を計算できない入力を表す]
///   フィールド: [
///     `NonFiniteSample`: `NaN`または無限大のsampleが含まれる。`index`は最初の位置
///   ]
/// }
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum LevelError {
    NonFiniteSample { index: usize },
}

impl std::fmt::Display for LevelError {
    /// {
    ///   責務: [`fmt`: エラーを人が読める文字列にする]
    ///   処理: [1: 位置つきの説明文を書き込む]
    ///   引数: [`formatter`: 書き込み先]
    ///   戻り値: [書き込みの成否]
    /// }
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::NonFiniteSample { index } => {
                write!(formatter, "non-finite microphone sample at index {index}")
            }
        }
    }
}

impl std::error::Error for LevelError {}

/// {
///   責務: [`measure`: マイクのサンプル列からRMSとピークを計算する]
///   処理: [
///     1: 各sampleが有限値か確認し、最初の非有限値で止める,
///     2: 二乗和を倍精度で積み、個数で割って平方根をとる,
///     3: 絶対値の最大をピークとする
///   ]
///   引数: [`samples`: 計測するモノラルのマイクsample列。空でもよい]
///   戻り値: [成功なら`LevelReading`。空の列はrms・peakとも0]
///   副作用: [なし。入力は読み取るだけ]
///   エラー: [`NaN`または無限大を含むと`NonFiniteSample`(位置つき)]
/// }
///
/// # Errors
/// Returns `NonFiniteSample` with the index of the first NaN or infinite sample.
#[allow(clippy::cast_precision_loss)]
pub fn measure(samples: &[f32]) -> Result<LevelReading, LevelError> {
    let mut square_sum = 0.0_f64;
    let mut peak = 0.0_f32;
    for (index, &sample) in samples.iter().enumerate() {
        if !sample.is_finite() {
            return Err(LevelError::NonFiniteSample { index });
        }
        square_sum += f64::from(sample) * f64::from(sample);
        peak = peak.max(sample.abs());
    }
    // RMSは非負で入力の絶対値の最大を超えないため、f32への変換で値域を超えず、丸めは意図した精度低下のみ。
    let rms = if samples.is_empty() {
        0.0
    } else {
        #[expect(
            clippy::cast_possible_truncation,
            reason = "RMSは入力のf32値域を超えず、丸めは意図した精度低下のみ"
        )]
        let value = (square_sum / samples.len() as f64).sqrt() as f32;
        value
    };
    Ok(LevelReading { rms, peak })
}
