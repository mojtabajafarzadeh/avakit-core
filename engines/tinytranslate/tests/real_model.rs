//! Optional smoke test against real TinyTranslate packs.
//!
//! Runs only when `AVAKIT_TEST_TINYTRANSLATE_DIR` points to a directory containing
//! `core.ttpack` and the `fa`, `de`, `en` language packs (plus optionally one add-on language);
//! nothing is downloaded automatically.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use tinytranslate::{SharedCore, TranslateOptions, Translator};

fn model_dir() -> Option<PathBuf> {
    let raw = std::env::var("AVAKIT_TEST_TINYTRANSLATE_DIR").ok()?;
    let dir = PathBuf::from(raw);
    dir.join("core.ttpack").is_file().then_some(dir)
}

fn load(dir: &Path, core: &Arc<SharedCore>, source: &str, target: &str) -> Translator {
    Translator::load_with_core(
        Arc::clone(core),
        dir.join(format!("{source}.ttpack")),
        dir.join(format!("{source}_in.ttpack")),
        dir.join(format!("{target}.ttpack")),
        dir.join(format!("{target}_out.ttpack")),
    )
    .expect("load language packs")
}

#[test]
fn translates_real_packs_when_available() {
    let Some(dir) = model_dir() else {
        return;
    };
    let core = Arc::new(SharedCore::from_file(dir.join("core.ttpack")).expect("load core"));
    let opts = TranslateOptions::default();
    for (source, target, text) in [
        ("fa", "en", "سلام دنیا"),
        ("en", "fa", "Hello world"),
        ("de", "fa", "Guten Morgen"),
    ] {
        let translator = load(&dir, &core, source, target);
        let out = translator.translate_with_options(text, opts);
        assert!(
            !out.trim().is_empty(),
            "{source}->{target} returned empty output"
        );
    }
    for language in ["ru", "fr", "es", "tr", "ar"] {
        let complete = ["", "_in", "_out"]
            .iter()
            .all(|suffix| dir.join(format!("{language}{suffix}.ttpack")).is_file());
        if complete {
            let translator = load(&dir, &core, language, "fa");
            let out = translator.translate_with_options("Hello", opts);
            assert!(
                !out.trim().is_empty(),
                "{language}->fa returned empty output"
            );
            break;
        }
    }
}
