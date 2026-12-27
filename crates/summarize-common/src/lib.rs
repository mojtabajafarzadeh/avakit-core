//! Shared helpers for summarization engines: text chunking and map-reduce orchestration.

use engine_sdk::engine::{EngineError, Result};

/// Split `text` into chunks of at most `max_chars` Unicode characters, preferring whitespace
/// boundaries so words are not cut in half. Returns an empty Vec for empty/whitespace input.
pub fn chunk_text(text: &str, max_chars: usize) -> Vec<String> {
    let max_chars = max_chars.max(1);
    let mut rest = text.trim();
    let mut chunks = Vec::new();
    while !rest.is_empty() {
        if rest.chars().count() <= max_chars {
            chunks.push(rest.to_string());
            break;
        }
        // End byte offset of the first `max_chars` characters.
        let mut byte_idx = 0usize;
        let mut count = 0usize;
        for (idx, ch) in rest.char_indices() {
            if count == max_chars {
                break;
            }
            byte_idx = idx + ch.len_utf8();
            count += 1;
        }
        let prefix = &rest[..byte_idx];
        let split_at = prefix
            .char_indices()
            .rev()
            .find(|(_, c)| c.is_whitespace())
            .map(|(i, _)| i)
            .filter(|&i| i > 0)
            .unwrap_or(byte_idx);
        let head = rest[..split_at].trim();
        if !head.is_empty() {
            chunks.push(head.to_string());
        }
        rest = rest[split_at..].trim_start();
    }
    chunks
}

/// Summarize `text` with a caller-supplied generation callback.
///
/// `generate(user_prompt)` returns `Ok(Some(reply))` with the model output, `Ok(None)` when the
/// job was cancelled, or `Err(e)` to abort. A short input is summarized in one request; a long
/// input is split with [`chunk_text`], each chunk is summarized separately and the partial
/// summaries are merged in a final request. `on_progress(done, total)` is called before each
/// request (total counts the chunk requests, the merge request is reported as `(total, total)`).
pub fn summarize_text<F, P>(
    text: &str,
    chunk_chars: usize,
    mut generate: F,
    mut on_progress: P,
) -> Result<Option<String>>
where
    F: FnMut(&str) -> Result<Option<String>>,
    P: FnMut(usize, usize),
{
    let chunks = chunk_text(text, chunk_chars);
    let total = chunks.len();
    if total == 0 {
        return Err(EngineError::new("invalid_input", "no text received"));
    }
    if total == 1 {
        on_progress(1, 1);
        let reply = generate(&chunks[0])?;
        return finish(reply);
    }
    let mut partials: Vec<String> = Vec::with_capacity(total);
    for (i, chunk) in chunks.iter().enumerate() {
        on_progress(i + 1, total);
        let prompt = format!(
            "بخش {} از {} از متن زیر را خلاصه کن و فقط خلاصهٔ همین بخش را بنویس:\n\n{}",
            i + 1,
            total,
            chunk
        );
        let Some(reply) = generate(&prompt)? else {
            return Ok(None);
        };
        let summary = require_summary(reply)?;
        partials.push(summary);
    }
    on_progress(total, total);
    let joined = partials
        .iter()
        .enumerate()
        .map(|(i, p)| format!("[{}/{}]\n{}", i + 1, total, p))
        .collect::<Vec<_>>()
        .join("\n\n");
    let prompt = format!(
        "خلاصه‌های زیر مربوط به بخش‌های مختلف یک متن است. آن‌ها را در یک خلاصهٔ واحد، منسجم و روان ادغام کن و فقط متن خلاصهٔ نهایی را بنویس:\n\n{}",
        joined
    );
    let reply = generate(&prompt)?;
    finish(reply)
}

fn finish(reply: Option<String>) -> Result<Option<String>> {
    let Some(reply) = reply else {
        return Ok(None);
    };
    Ok(Some(require_summary(reply)?))
}

fn require_summary(reply: String) -> Result<String> {
    let summary = reply.trim().to_string();
    if summary.is_empty() {
        return Err(EngineError::new(
            "internal",
            "model returned an empty summary",
        ));
    }
    Ok(summary)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn char_len(s: &str) -> usize {
        s.chars().count()
    }

    #[test]
    fn chunk_text_short_and_empty() {
        assert!(chunk_text("   \n\t ", 100).is_empty());
        assert_eq!(
            chunk_text("  سلام دنیا  ", 100),
            vec!["سلام دنیا".to_string()]
        );
    }

    #[test]
    fn chunk_text_respects_limit_and_word_boundaries() {
        let text = "کلمه ".repeat(50);
        let chunks = chunk_text(&text, 40);
        assert!(chunks.len() > 1);
        for c in &chunks {
            assert!(char_len(c) <= 40, "chunk too long: {c}");
            assert!(!c.is_empty());
            assert!(c.starts_with("کلمه"), "word was split: {c}");
        }
        let rebuilt = chunks.join(" ");
        assert_eq!(
            rebuilt.split_whitespace().count(),
            text.split_whitespace().count()
        );
    }

    #[test]
    fn chunk_text_handles_a_single_long_word() {
        let word = "ا".repeat(95);
        let chunks = chunk_text(&word, 40);
        assert_eq!(chunks.len(), 3);
        assert!(chunks.iter().all(|c| char_len(c) <= 40));
        assert_eq!(chunks.concat(), word);
    }

    #[test]
    fn summarize_text_single_chunk() {
        let mut prompts = Vec::new();
        let mut progress = Vec::new();
        let out = summarize_text(
            "متن کوتاه",
            1000,
            |p| {
                prompts.push(p.to_string());
                Ok(Some("  خلاصه  ".to_string()))
            },
            |done, total| progress.push((done, total)),
        )
        .unwrap();
        assert_eq!(out.as_deref(), Some("خلاصه"));
        assert_eq!(prompts, vec!["متن کوتاه".to_string()]);
        assert_eq!(progress, vec![(1, 1)]);
    }

    #[test]
    fn summarize_text_map_reduce() {
        let text = "کلمه ".repeat(40);
        let mut calls = 0usize;
        let mut progress = Vec::new();
        let out = summarize_text(
            &text,
            40,
            |p| {
                calls += 1;
                if p.contains("ادغام کن") {
                    Ok(Some("نهایی".to_string()))
                } else {
                    assert!(p.contains("بخش "));
                    Ok(Some(format!("خلاصه {}", calls)))
                }
            },
            |done, total| progress.push((done, total)),
        )
        .unwrap();
        assert_eq!(out.as_deref(), Some("نهایی"));
        let chunks = chunk_text(&text, 40).len();
        assert!(chunks > 1);
        assert_eq!(calls, chunks + 1);
        assert_eq!(progress.last().copied(), Some((chunks, chunks)));
    }

    #[test]
    fn summarize_text_cancel_and_empty_input() {
        let mut calls = 0usize;
        let out = summarize_text(
            "متن",
            1000,
            |_| {
                calls += 1;
                Ok(None)
            },
            |_, _| {},
        )
        .unwrap();
        assert_eq!(out, None);
        assert_eq!(calls, 1);
        let err = summarize_text("   ", 1000, |_| Ok(Some("x".into())), |_, _| {}).unwrap_err();
        assert_eq!(err.code, "invalid_input");
    }
}
