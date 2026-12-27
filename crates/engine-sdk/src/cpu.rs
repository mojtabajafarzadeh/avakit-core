//! CPU feature check run before the protocol loop starts (PLAN §8: "CPU without AVX2 gives a
//! readable error, not a crash").
//!
//! The inference libraries linked into engines (ONNX Runtime, sherpa-onnx, pokka-core,
//! tinyasr) select their SIMD kernels with runtime CPU detection and fall back to scalar/SSE2
//! code, but on an x86_64 CPU without AVX2 they are extremely slow (or fail inside the native
//! library with an unclear message). We therefore refuse to start with a clear message on
//! stderr and a non-zero exit code instead of crashing later.
//!
//! Override for testing or for deliberately slow machines: `AVAKIT_ALLOW_NO_AVX2=1`.

/// Required x86_64 baseline for the engines.
pub const REQUIRED_FEATURES: &[&str] = &["avx2"];

/// Returns `Err(message)` when the CPU lacks a required feature and the override is not set.
pub fn check_cpu_features() -> Result<(), String> {
    check_with(
        std::env::var("AVAKIT_ALLOW_NO_AVX2").ok().as_deref(),
        cfg!(target_arch = "x86_64"),
        has_avx2(),
    )
}

/// Pure decision logic (unit tested for every combination).
pub fn check_with(override_value: Option<&str>, is_x86_64: bool, avx2: bool) -> Result<(), String> {
    if override_value == Some("1") {
        return Ok(());
    }
    if is_x86_64 && !avx2 {
        return Err(
            "CPU does not support AVX2. This engine needs an x86_64 CPU with AVX2 (Intel Haswell / \
             AMD Excavator or newer). Set AVAKIT_ALLOW_NO_AVX2=1 to try anyway (it will be very \
             slow or may fail inside the native inference library)."
                .to_string(),
        );
    }
    Ok(())
}

#[cfg(target_arch = "x86_64")]
fn has_avx2() -> bool {
    std::arch::is_x86_feature_detected!("avx2")
}

#[cfg(not(target_arch = "x86_64"))]
fn has_avx2() -> bool {
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_avx2_is_rejected_with_readable_message() {
        let err = check_with(None, true, false).unwrap_err();
        assert!(err.contains("AVX2"), "{err}");
        assert!(err.contains("AVAKIT_ALLOW_NO_AVX2=1"), "{err}");
    }

    #[test]
    fn override_allows_missing_avx2() {
        assert!(check_with(Some("1"), true, false).is_ok());
    }

    #[test]
    fn override_other_value_does_not_bypass() {
        assert!(check_with(Some("0"), true, false).is_err());
        assert!(check_with(Some("yes"), true, false).is_err());
    }

    #[test]
    fn avx2_present_is_ok() {
        assert!(check_with(None, true, true).is_ok());
    }

    #[test]
    fn non_x86_64_is_not_checked() {
        assert!(check_with(None, false, false).is_ok());
    }

    #[test]
    fn current_cpu_check_matches_detection() {
        let res = check_with(None, cfg!(target_arch = "x86_64"), has_avx2());
        assert_eq!(res.is_ok(), !cfg!(target_arch = "x86_64") || has_avx2());
    }
}
