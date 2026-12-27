//! Integer and decimal numbers to spoken Persian words.

const ONES: [&str; 10] = [
    "صفر", "یک", "دو", "سه", "چهار", "پنج", "شش", "هفت", "هشت", "نه",
];
const TEENS: [&str; 10] = [
    "ده",
    "یازده",
    "دوازده",
    "سیزده",
    "چهارده",
    "پانزده",
    "شانزده",
    "هفده",
    "هجده",
    "نوزده",
];
const TENS: [&str; 10] = [
    "",
    "",
    "بیست",
    "سی",
    "چهل",
    "پنجاه",
    "شصت",
    "هفتاد",
    "هشتاد",
    "نود",
];
const HUNDREDS: [&str; 10] = [
    "",
    "صد",
    "دویست",
    "سیصد",
    "چهارصد",
    "پانصد",
    "ششصد",
    "هفتصد",
    "هشتصد",
    "نهصد",
];
const SCALES: [&str; 10] = [
    "",
    "هزار",
    "میلیون",
    "میلیارد",
    "هزار میلیارد",
    "میلیون میلیارد",
    "میلیارد میلیارد",
    "",
    "",
    "",
];

/// Convert an unsigned integer (< 10^21) to Persian words. "0" -> "صفر".
pub fn integer_to_words(mut n: u128) -> String {
    if n == 0 {
        return ONES[0].to_string();
    }
    let mut groups: Vec<u128> = Vec::new();
    while n > 0 {
        groups.push(n % 1000);
        n /= 1000;
    }
    let mut parts: Vec<String> = Vec::new();
    for (idx, g) in groups.iter().enumerate().rev() {
        let g = *g;
        if g == 0 {
            continue;
        }
        let w = group_to_words(g);
        if idx < SCALES.len() && !SCALES[idx].is_empty() {
            // "یک هزار" -> "هزار" (Persian commonly drops یک before هزار)
            if g == 1 && idx == 1 {
                parts.push("هزار".to_string());
            } else {
                parts.push(format!("{w} {}", SCALES[idx]));
            }
        } else {
            parts.push(w);
        }
    }
    parts.join(" و ")
}

fn group_to_words(g: u128) -> String {
    let h = (g / 100) as usize;
    let rest = (g % 100) as usize;
    let mut parts: Vec<&str> = Vec::new();
    if h > 0 {
        parts.push(HUNDREDS[h]);
    }
    if rest > 0 {
        if rest < 10 {
            parts.push(ONES[rest]);
        } else if rest < 20 {
            parts.push(TEENS[rest - 10]);
        } else {
            let t = rest / 10;
            let o = rest % 10;
            parts.push(TENS[t]);
            if o > 0 {
                parts.push(ONES[o]);
            }
        }
    }
    parts.join(" و ")
}

/// Convert a number string (ASCII digits, optional thousands separators and decimal point)
/// to Persian words. Persian decimal separator '٫' is accepted too.
pub fn number_to_words(s: &str) -> String {
    let s = s.trim().replace([',', '٬'], "").replace('٫', ".");
    if s.is_empty() {
        return String::new();
    }
    let (int_part, frac_part) = match s.split_once('.') {
        Some((a, b)) => (a, Some(b)),
        None => (s.as_str(), None),
    };
    let int_val: u128 = match int_part.parse() {
        Ok(v) => v,
        Err(_) => return s,
    };
    let mut words = integer_to_words(int_val);
    if let Some(frac) = frac_part
        && !frac.is_empty()
        && frac.chars().all(|c| c.is_ascii_digit())
    {
        words.push_str(" ممیز ");
        words.push_str(
            &frac
                .chars()
                .map(|c| ONES[c.to_digit(10).unwrap() as usize])
                .collect::<Vec<_>>()
                .join(" و "),
        );
    }
    words
}

/// Replace every run of ASCII digits (with optional separators) in `text` with Persian words.
/// Persian and Arabic-Indic digits are converted to ASCII first.
pub fn digits_to_words(text: &str) -> String {
    let text = crate::normalize_digits(text);
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        if chars[i].is_ascii_digit() {
            let start = i;
            while i < chars.len()
                && (chars[i].is_ascii_digit()
                    || chars[i] == ','
                    || chars[i] == '.'
                    || chars[i] == '٬')
            {
                // don't swallow a trailing sentence dot
                if chars[i] == '.' && (i + 1 >= chars.len() || !chars[i + 1].is_ascii_digit()) {
                    break;
                }
                i += 1;
            }
            let run: String = chars[start..i].iter().collect();
            out.push_str(&number_to_words(&run));
            continue;
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn zero_to_nine() {
        let exp = [
            "صفر", "یک", "دو", "سه", "چهار", "پنج", "شش", "هفت", "هشت", "نه",
        ];
        for (i, e) in exp.iter().enumerate() {
            assert_eq!(integer_to_words(i as u128), *e);
        }
    }

    #[test]
    fn teens_and_tens() {
        assert_eq!(integer_to_words(10), "ده");
        assert_eq!(integer_to_words(11), "یازده");
        assert_eq!(integer_to_words(19), "نوزده");
        assert_eq!(integer_to_words(20), "بیست");
        assert_eq!(integer_to_words(21), "بیست و یک");
        assert_eq!(integer_to_words(99), "نود و نه");
    }

    #[test]
    fn hundreds() {
        assert_eq!(integer_to_words(100), "صد");
        assert_eq!(integer_to_words(101), "صد و یک");
        assert_eq!(integer_to_words(123), "صد و بیست و سه");
        assert_eq!(integer_to_words(999), "نهصد و نود و نه");
    }

    #[test]
    fn thousands_and_beyond() {
        assert_eq!(integer_to_words(1000), "هزار");
        assert_eq!(integer_to_words(1001), "هزار و یک");
        assert_eq!(integer_to_words(2014), "دو هزار و چهارده");
        assert_eq!(integer_to_words(1_000_000), "یک میلیون");
        assert_eq!(
            integer_to_words(1_234_567),
            "یک میلیون و دویست و سی و چهار هزار و پانصد و شصت و هفت"
        );
        assert_eq!(integer_to_words(1_000_000_000), "یک میلیارد");
    }

    #[test]
    fn decimals() {
        assert_eq!(number_to_words("3.14"), "سه ممیز یک و چهار");
        assert_eq!(number_to_words("1,234"), "هزار و دویست و سی و چهار");
        assert_eq!(number_to_words("0.5"), "صفر ممیز پنج");
    }

    #[test]
    fn digits_in_text() {
        assert_eq!(digits_to_words("در سال 2014"), "در سال دو هزار و چهارده");
        assert_eq!(digits_to_words("۳۰ زبان"), "سی زبان");
        assert_eq!(digits_to_words("ساعت 12:30"), "ساعت دوازده:سی");
        assert_eq!(digits_to_words("جمله 1."), "جمله یک.");
    }

    #[test]
    fn no_digits_unchanged() {
        assert_eq!(digits_to_words("سلام دنیا"), "سلام دنیا");
        assert_eq!(digits_to_words(""), "");
    }

    #[test]
    fn invalid_number_kept_literal() {
        assert_eq!(number_to_words("12a"), "12a");
        assert_eq!(number_to_words(""), "");
    }

    #[test]
    fn large_numbers() {
        assert_eq!(
            integer_to_words(123_456_789),
            "صد و بیست و سه میلیون و چهارصد و پنجاه و شش هزار و هفتصد و هشتاد و نه"
        );
    }
}
