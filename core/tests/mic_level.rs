//! Deterministic checks for the microphone level measurement (#13): RMS, peak,
//! empty blocks and rejection of non-finite samples.
//!
//! Exact float comparison is intentional for values that are exact in f32, and the
//! small casts build test signals.
#![allow(clippy::float_cmp, clippy::cast_precision_loss)]

use open_karaoke_core::mic_level::{LevelError, LevelReading, measure};

#[test]
fn empty_block_reads_zero() {
    assert_eq!(
        measure(&[]),
        Ok(LevelReading {
            rms: 0.0,
            peak: 0.0
        })
    );
}

#[test]
fn silence_reads_zero() {
    assert_eq!(
        measure(&[0.0; 64]),
        Ok(LevelReading {
            rms: 0.0,
            peak: 0.0
        })
    );
}

#[test]
fn constant_signal_has_rms_equal_to_its_level() {
    let reading = measure(&[0.5; 32]).unwrap();
    assert_eq!(reading.rms, 0.5);
    assert_eq!(reading.peak, 0.5);
}

#[test]
fn peak_uses_absolute_value() {
    let reading = measure(&[0.1, -0.8, 0.3]).unwrap();
    assert_eq!(reading.peak, 0.8);
}

#[test]
fn rms_of_alternating_signal_matches_formula() {
    // sqrt((0.6^2 + 0.2^2 + 0.6^2 + 0.2^2) / 4) = sqrt(0.2) for a [0.6, 0.2, -0.6, -0.2] block.
    let reading = measure(&[0.6, 0.2, -0.6, -0.2]).unwrap();
    assert!((reading.rms - 0.2_f32.sqrt()).abs() < 1e-6);
    assert_eq!(reading.peak, 0.6);
}

#[test]
fn sine_rms_is_amplitude_over_root_two() {
    let amplitude = 0.9_f32;
    let samples: Vec<f32> = (0..4800)
        .map(|n| amplitude * (2.0 * std::f32::consts::PI * 100.0 * n as f32 / 48_000.0).sin())
        .collect();
    let reading = measure(&samples).unwrap();
    assert!((reading.rms - amplitude / 2.0_f32.sqrt()).abs() < 1e-3);
    assert!((reading.peak - amplitude).abs() < 1e-3);
}

#[test]
fn nan_is_rejected_with_its_index() {
    assert_eq!(
        measure(&[0.1, f32::NAN, 0.2]),
        Err(LevelError::NonFiniteSample { index: 1 })
    );
}

#[test]
fn infinity_is_rejected_with_its_index() {
    assert_eq!(
        measure(&[0.1, 0.2, f32::NEG_INFINITY]),
        Err(LevelError::NonFiniteSample { index: 2 })
    );
}

#[test]
fn nan_in_first_position_reports_index_zero() {
    assert_eq!(
        measure(&[f32::NAN, 0.5]),
        Err(LevelError::NonFiniteSample { index: 0 })
    );
}

#[test]
fn only_the_first_non_finite_sample_is_reported() {
    assert_eq!(
        measure(&[0.1, f32::NAN, f32::INFINITY]),
        Err(LevelError::NonFiniteSample { index: 1 })
    );
}

#[test]
fn very_large_finite_values_do_not_overflow() {
    // The square sum is accumulated in f64, so f32::MAX squared must not become infinity.
    let reading = measure(&[f32::MAX; 8]).unwrap();
    assert!(reading.rms.is_finite());
    assert_eq!(reading.rms, f32::MAX);
    assert_eq!(reading.peak, f32::MAX);
}

#[test]
fn large_negative_value_reads_absolute_peak_without_overflow() {
    let reading = measure(&[f32::MIN, 0.0]).unwrap();
    // rms = |MIN| / sqrt(2) over two samples.
    let expected = f64::from(f32::MAX) / 2.0_f64.sqrt();
    assert_eq!(reading.peak, f32::MAX);
    assert!(reading.rms.is_finite());
    assert!((f64::from(reading.rms) - expected).abs() / f64::from(f32::MAX) < 1e-6);
}
