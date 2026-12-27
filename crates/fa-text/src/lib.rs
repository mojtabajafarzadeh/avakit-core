//! Persian text normalization for TTS input (`crates/fa-text` in docs/structure.md).
//!
//! Converts numbers, Persian dates (Jalali), percentages, currencies, units and ZWNJ spacing
//! into spoken Persian words before the text reaches the TTS engine, because pokka's
//! built-in normalizer has no Persian-specific rules (docs/architecture.md §10.2).
//!
//! Pure functions, no external dependencies.

pub mod digits;
pub mod jalali;

pub use digits::{digits_to_words, number_to_words};
pub use jalali::{gregorian_date_to_words, jalali_date_to_words};

/// Characters that Persian speakers expect as words.
pub const PERSIAN_DIGITS: [char; 10] = ['۰', '۱', '۲', '۳', '۴', '۵', '۶', '۷', '۸', '۹'];

/// Convert Persian/Arabic-Indic digits to ASCII digits (leaving other characters untouched).
pub fn normalize_digits(text: &str) -> String {
    text.chars()
        .map(|c| match c {
            '\u{06F0}'..='\u{06F9}' => char::from(b'0' + (c as u32 - 0x06F0) as u8),
            '\u{0660}'..='\u{0669}' => char::from(b'0' + (c as u32 - 0x0660) as u8),
            _ => c,
        })
        .collect()
}

/// Full normalization pipeline used before TTS.
/// Order matters: percent, dates, clock times and currency are recognized while digits are
/// still digits; remaining numbers are converted to words at the end.
pub fn normalize_for_tts(text: &str) -> String {
    let s = normalize_digits(text);
    let s = percent_to_words(&s);
    let s = jalali_date_to_words(&s);
    let s = time_to_words(&s);
    let s = currency_to_words(&s);
    let s = digits_to_words(&s);
    let s = units_to_words(&s);
    fix_zwnj(&s)
}

/// Replace "NN%" or "NN درصد" with "NN درصد" / "درصد" word forms.
pub fn percent_to_words(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let chars: Vec<char> = text.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        if chars[i].is_ascii_digit() {
            let start = i;
            while i < chars.len()
                && (chars[i].is_ascii_digit() || chars[i] == '.' || chars[i] == ',')
            {
                i += 1;
            }
            let num: String = chars[start..i].iter().collect();
            if i < chars.len() && chars[i] == '%' {
                out.push_str(&number_to_words(&num));
                out.push_str(" درصد");
                i += 1;
                continue;
            }
            out.push_str(&num);
            continue;
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

/// Clock times `H:MM` / `HH:MM` -> spoken Persian ("دوازده و سی دقیقه").
///
/// Only 24-hour times with exactly two minute digits are recognized, and only when nothing
/// digit-like or another `:` follows, so ratios ("3:1") and `HH:MM:SS` fall through to
/// `digits_to_words` untouched.
pub fn time_to_words(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        if chars[i].is_ascii_digit() {
            let start = i;
            while i < chars.len() && chars[i].is_ascii_digit() {
                i += 1;
            }
            if i < chars.len() && chars[i] == ':' {
                let mut j = i + 1;
                while j < chars.len() && chars[j].is_ascii_digit() {
                    j += 1;
                }
                let hour: String = chars[start..i].iter().collect();
                let minute: String = chars[i + 1..j].iter().collect();
                let trailing_ok =
                    j >= chars.len() || (chars[j] != ':' && !chars[j].is_ascii_digit());
                let h: u32 = hour.parse().unwrap_or(u32::MAX);
                let m: u32 = minute.parse().unwrap_or(u32::MAX);
                if hour.len() <= 2 && minute.len() == 2 && h <= 23 && m <= 59 && trailing_ok {
                    if h == 0 {
                        if m == 0 {
                            out.push_str(&number_to_words("0"));
                        } else {
                            out.push_str(&number_to_words(&minute));
                            out.push_str(" دقیقه");
                        }
                    } else {
                        out.push_str(&number_to_words(&hour));
                        if m > 0 {
                            out.push_str(" و ");
                            out.push_str(&number_to_words(&minute));
                            out.push_str(" دقیقه");
                        }
                    }
                    i = j;
                    continue;
                }
            }
            for &c in &chars[start..i] {
                out.push(c);
            }
            continue;
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

/// Currency markers: "$N" -> "N دلار"; تومان/ریال are already words and stay as they are.
pub fn currency_to_words(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let chars: Vec<char> = text.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        if chars[i] == '$' {
            let mut j = i + 1;
            while j < chars.len()
                && (chars[j].is_ascii_digit() || chars[j] == ',' || chars[j] == '.')
            {
                j += 1;
            }
            let num: String = chars[i + 1..j].iter().collect();
            if !num.is_empty() {
                out.push_str(&number_to_words(&num));
                out.push_str(" دلار");
                i = j;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

/// Common unit abbreviations (°C, °F, km/h) expanded to Persian words. A separating space is
/// inserted only where the unit touches a digit/word, so unrelated spacing in the rest of the
/// text is left untouched.
pub fn units_to_words(text: &str) -> String {
    let replacements = [
        ("°C", "درجه سانتی‌گراد"),
        ("°F", "درجه فارنهایت"),
        ("km/h", "کیلومتر بر ساعت"),
    ];
    let mut s = text.to_string();
    for (from, to) in replacements {
        s = replace_unit(&s, from, to);
    }
    s
}

fn replace_unit(text: &str, from: &str, to: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(pos) = rest.find(from) {
        out.push_str(&rest[..pos]);
        if let Some(c) = out.chars().last()
            && !c.is_whitespace()
        {
            out.push(' ');
        }
        out.push_str(to);
        if let Some(c) = rest[pos + from.len()..].chars().next()
            && !c.is_whitespace()
            && !is_closing_punct(c)
        {
            out.push(' ');
        }
        rest = &rest[pos + from.len()..];
    }
    out.push_str(rest);
    out
}

fn is_closing_punct(c: char) -> bool {
    matches!(
        c,
        '.' | ',' | ';' | ':' | '!' | '?' | ')' | ']' | '}' | '،' | '؛' | '؟' | '»' | '…'
    )
}

/// Normalize whitespace to single spaces.
pub fn normalize_spaces(text: &str) -> String {
    text.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Normalize ZWNJ spacing for spoken text: keep ZWNJ between letters (it marks a half-space),
/// and drop any stray ZWNJ next to spaces or punctuation.
pub fn fix_zwnj(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    for (i, &c) in chars.iter().enumerate() {
        if c == '\u{200C}' {
            let prev_ok = i > 0 && chars[i - 1].is_alphabetic();
            let next_ok = i + 1 < chars.len() && chars[i + 1].is_alphabetic();
            if prev_ok && next_ok {
                out.push(c);
            }
            continue;
        }
        out.push(c);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn digits_persian_and_arabic_to_ascii() {
        assert_eq!(normalize_digits("۱۲۳۴۵۶۷۸۹۰"), "1234567890");
        assert_eq!(normalize_digits("١٢٣"), "123");
        assert_eq!(normalize_digits("abc ۱۲"), "abc 12");
    }

    #[test]
    fn percent_sign_becomes_word() {
        assert_eq!(percent_to_words("50%"), "پنجاه درصد");
        assert_eq!(
            percent_to_words("12.5% تخفیف"),
            "دوازده ممیز پنج درصد تخفیف"
        );
        assert_eq!(percent_to_words("بدون درصد"), "بدون درصد");
    }

    #[test]
    fn dollar_currency() {
        assert_eq!(currency_to_words("$100"), "صد دلار");
        assert_eq!(currency_to_words("قیمت $1,000 است"), "قیمت هزار دلار است");
    }

    #[test]
    fn units_and_symbols() {
        assert_eq!(units_to_words("25°C"), "25 درجه سانتی‌گراد");
        assert_eq!(
            units_to_words("دمای 25°C امروز"),
            "دمای 25 درجه سانتی‌گراد امروز"
        );
    }

    #[test]
    fn units_do_not_touch_unrelated_spacing() {
        assert_eq!(units_to_words("25°C."), "25 درجه سانتی‌گراد.");
        assert_eq!(units_to_words("°C"), "درجه سانتی‌گراد");
        assert_eq!(
            units_to_words("دمای 25°C امروز"),
            "دمای 25 درجه سانتی‌گراد امروز"
        );
        assert_eq!(normalize_for_tts("الف  ب"), "الف  ب");
    }

    #[test]
    fn clock_times_become_words() {
        assert_eq!(normalize_for_tts("ساعت 12:30"), "ساعت دوازده و سی دقیقه");
        assert_eq!(normalize_for_tts("ساعت ۸:۰۰"), "ساعت هشت");
        assert_eq!(normalize_for_tts("08:05"), "هشت و پنج دقیقه");
        assert_eq!(normalize_for_tts("00:30"), "سی دقیقه");
        assert_eq!(normalize_for_tts("نسبت 3:1"), "نسبت سه:یک");
        assert_eq!(time_to_words("12:30:45"), "12:30:45");
    }

    #[test]
    fn zwnj_kept_between_letters_and_dropped_elsewhere() {
        assert_eq!(fix_zwnj("می\u{200C}رود"), "می\u{200C}رود");
        assert_eq!(fix_zwnj("سلام \u{200C}دنیا"), "سلام دنیا");
        assert_eq!(fix_zwnj("\u{200C}ابتدا"), "ابتدا");
        assert_eq!(fix_zwnj("پایان\u{200C}"), "پایان");
    }

    #[test]
    fn full_pipeline_sentence() {
        let out = normalize_for_tts("این کتاب در 2014/04/21 با 30% تخفیف به قیمت $100 فروخته شد.");
        assert_eq!(
            out,
            "این کتاب در اول اردیبهشت هزار و سیصد و نود و سه با سی درصد تخفیف به قیمت صد دلار فروخته شد."
        );
    }

    #[test]
    fn plain_persian_untouched() {
        let s = "سلام، این یک آزمایش ساده است. صدای من را می‌شنوید؟";
        assert_eq!(normalize_for_tts(s), s);
    }
}

#[cfg(test)]
mod more_tests {
    use super::*;
    use crate::digits::{integer_to_words, number_to_words};

    #[test]
    fn comma_in_persian_text_is_not_a_number() {
        assert_eq!(
            normalize_for_tts("سلام، حال شما چطور است؟"),
            "سلام، حال شما چطور است؟"
        );
    }

    #[test]
    fn persian_digits_converted_in_pipeline() {
        assert_eq!(normalize_for_tts("۳۰ زبان"), "سی زبان");
        assert_eq!(normalize_for_tts("سال ۱۳۹۳"), "سال هزار و سیصد و نود و سه");
    }

    #[test]
    fn arabic_indic_digits_converted() {
        assert_eq!(normalize_for_tts("١٢٣"), "صد و بیست و سه");
    }

    #[test]
    fn percent_with_persian_digits() {
        assert_eq!(normalize_for_tts("۵۰%"), "پنجاه درصد");
    }

    #[test]
    fn date_year_only_is_not_a_date() {
        // no month/day: stays a normal number
        assert_eq!(jalali_date_to_words("1393"), "1393");
    }

    #[test]
    fn invalid_date_like_string_kept() {
        // month 13 is not a date
        assert_eq!(jalali_date_to_words("1393/13/01"), "1393/13/01");
    }

    #[test]
    fn pipeline_date_then_number() {
        let out = normalize_for_tts("در 1393/02/01 و 30 روز بعد");
        assert_eq!(out, "در اول اردیبهشت هزار و سیصد و نود و سه و سی روز بعد");
    }

    #[test]
    fn number_with_decimal_and_thousands() {
        assert_eq!(number_to_words("1,250.5"), "هزار و دویست و پنجاه ممیز پنج");
    }

    #[test]
    fn digits_adjacent_to_punctuation() {
        assert_eq!(digits_to_words("(123)"), "(صد و بیست و سه)");
        assert_eq!(digits_to_words("123."), "صد و بیست و سه.");
        assert_eq!(digits_to_words("123?"), "صد و بیست و سه?");
    }

    #[test]
    fn hundred_thousands_boundary() {
        assert_eq!(integer_to_words(100_000), "صد هزار");
        assert_eq!(integer_to_words(101_000), "صد و یک هزار");
        assert_eq!(integer_to_words(1_000_000_000_000), "یک هزار میلیارد");
    }

    #[test]
    fn currency_at_end_of_sentence() {
        assert_eq!(
            normalize_for_tts("قیمت آن $250 بود."),
            "قیمت آن دویست و پنجاه دلار بود."
        );
    }

    #[test]
    fn dollar_without_number_untouched() {
        assert_eq!(currency_to_words("علامت $"), "علامت $");
    }

    #[test]
    fn percent_sign_without_number_untouched() {
        assert_eq!(percent_to_words("علامت %"), "علامت %");
    }

    #[test]
    fn units_fahrenheit_and_speed() {
        assert_eq!(
            normalize_for_tts("72°F و 120km/h"),
            "هفتاد و دو درجه فارنهایت و صد و بیست کیلومتر بر ساعت"
        );
    }

    #[test]
    fn zwnj_inside_words_preserved_in_pipeline() {
        let s = "می‌خواهم به‌زودی بروم";
        assert_eq!(normalize_for_tts(s), s);
    }

    #[test]
    fn mixed_english_and_persian_numbers() {
        assert_eq!(
            normalize_for_tts("PDF را 2 بار باز کردم"),
            "PDF را دو بار باز کردم"
        );
    }

    #[test]
    fn empty_and_whitespace_inputs() {
        assert_eq!(normalize_digits(""), "");
        assert_eq!(digits_to_words(""), "");
        assert_eq!(jalali_date_to_words(""), "");
        assert_eq!(percent_to_words(""), "");
        assert_eq!(currency_to_words(""), "");
        assert_eq!(fix_zwnj(""), "");
        assert_eq!(normalize_for_tts(""), "");
    }

    #[test]
    fn normalizer_idempotent_on_plain_text() {
        let s = "کتاب انسان خردمند سرانجام در اختیار فارسی‌زبانان قرار می‌گیرد.";
        assert_eq!(normalize_for_tts(s), s);
    }
}
