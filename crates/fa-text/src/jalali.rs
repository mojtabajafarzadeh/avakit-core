//! Jalali (Persian) and Gregorian date conversion to spoken Persian.
//!
//! "۱۳۹۳/۰۱/۰۵" or "۱۳۹۳-۰۱-۰۵" -> "پنجم فروردین هزار و سیصد و نود و سه".
//! "2014/05/12" -> Gregorian date converted to Jalali first.

const MONTHS: [&str; 12] = [
    "فروردین",
    "اردیبهشت",
    "خرداد",
    "تیر",
    "مرداد",
    "شهریور",
    "مهر",
    "آبان",
    "آذر",
    "دی",
    "بهمن",
    "اسفند",
];

const ORDINALS: [&str; 31] = [
    "اول",
    "دوم",
    "سوم",
    "چهارم",
    "پنجم",
    "ششم",
    "هفتم",
    "هشتم",
    "نهم",
    "دهم",
    "یازدهم",
    "دوازدهم",
    "سیزدهم",
    "چهاردهم",
    "پانزدهم",
    "شانزدهم",
    "هفدهم",
    "هجدهم",
    "نوزدهم",
    "بیستم",
    "بیست و یکم",
    "بیست و دوم",
    "بیست و سوم",
    "بیست و چهارم",
    "بیست و پنجم",
    "بیست و ششم",
    "بیست و هفتم",
    "بیست و هشتم",
    "بیست و نهم",
    "سی‌ام",
    "سی و یکم",
];

/// Convert Gregorian (year, month, day) to Jalali (year, month, day) — standard algorithm
/// (jdf-style), valid for 1900..2100.
pub fn gregorian_to_jalali(gy: i64, gm: i64, gd: i64) -> (i64, i64, i64) {
    let g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
    let gy2 = if gm > 2 { gy + 1 } else { gy };
    let mut days = 355666 + (365 * gy) + ((gy2 + 3) / 4) - ((gy2 + 99) / 100)
        + ((gy2 + 399) / 400)
        + gd
        + g_d_m[(gm - 1) as usize];
    let mut jy = -1595 + (33 * (days / 12053));
    days %= 12053;
    jy += 4 * (days / 1461);
    days %= 1461;
    if days > 365 {
        jy += (days - 1) / 365;
        days = (days - 1) % 365;
    }
    let jm: i64;
    let jd: i64;
    if days < 186 {
        jm = 1 + days / 31;
        jd = 1 + days % 31;
    } else {
        jm = 7 + (days - 186) / 30;
        jd = 1 + (days - 186) % 30;
    }
    (jy, jm, jd)
}

/// Convert Jalali (year, month, day) to Gregorian (year, month, day).
pub fn jalali_to_gregorian(jy: i64, jm: i64, jd: i64) -> (i64, i64, i64) {
    let jy = jy + 1595;
    let mut days = -355668 + (365 * jy) + ((jy / 33) * 8) + (((jy % 33) + 3) / 4) + jd;
    if jm < 7 {
        days += (jm - 1) * 31;
    } else {
        days += ((jm - 7) * 30) + 186;
    }
    let mut gy = 400 * (days / 146097);
    days %= 146097;
    if days > 36524 {
        days -= 1;
        gy += 100 * (days / 36524);
        days %= 36524;
        if days >= 365 {
            days += 1;
        }
    }
    gy += 4 * (days / 1461);
    days %= 1461;
    if days > 365 {
        gy += (days - 1) / 365;
        days = (days - 1) % 365;
    }
    let gd = days + 1;
    let leap = (gy % 4 == 0 && gy % 100 != 0) || (gy % 400 == 0);
    let sal_a = [
        0,
        31,
        if leap { 29 } else { 28 },
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ];
    let mut gm = 0i64;
    let mut d = gd;
    for (m, &da) in sal_a.iter().enumerate().skip(1) {
        if d <= da {
            gm = m as i64;
            break;
        }
        d -= da;
    }
    (gy, gm, d)
}

/// Spoken form of a Jalali date: day ordinal + month name + year words.
pub fn jalali_to_words(jy: i64, jm: i64, jd: i64) -> String {
    let day = if (1..=31).contains(&jd) {
        ORDINALS[(jd - 1) as usize]
    } else {
        ""
    };
    let month = if (1..=12).contains(&jm) {
        MONTHS[(jm - 1) as usize]
    } else {
        ""
    };
    format!(
        "{} {} {}",
        day,
        month,
        crate::digits::integer_to_words(jy.max(0) as u128)
    )
}

/// Convert a numeric date `YYYY/MM/DD` or `YYYY-MM-DD` to spoken Jalali.
/// Years >= 1700 are treated as Gregorian and converted; years 1200..=1700 as Jalali.
pub fn jalali_date_to_words(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        if chars[i].is_ascii_digit() {
            let start = i;
            while i < chars.len() && chars[i].is_ascii_digit() {
                i += 1;
            }
            let y: String = chars[start..i].iter().collect();
            if i + 1 < chars.len()
                && (chars[i] == '/' || chars[i] == '-')
                && chars[i + 1].is_ascii_digit()
            {
                let sep = chars[i];
                let m_start = i + 1;
                let mut j = m_start;
                while j < chars.len() && chars[j].is_ascii_digit() {
                    j += 1;
                }
                let m: String = chars[m_start..j].iter().collect();
                if j < chars.len()
                    && chars[j] == sep
                    && j + 1 < chars.len()
                    && chars[j + 1].is_ascii_digit()
                {
                    let d_start = j + 1;
                    let mut k = d_start;
                    while k < chars.len() && chars[k].is_ascii_digit() {
                        k += 1;
                    }
                    let d: String = chars[d_start..k].iter().collect();
                    if y.len() == 4 && !m.is_empty() && !d.is_empty() {
                        let (yv, mv, dv) = (
                            y.parse::<i64>().unwrap_or(0),
                            m.parse::<i64>().unwrap_or(0),
                            d.parse::<i64>().unwrap_or(0),
                        );
                        if (1..=12).contains(&mv) && (1..=31).contains(&dv) {
                            let (jy, jm, jd) = if yv >= 1700 {
                                gregorian_to_jalali(yv, mv, dv)
                            } else {
                                (yv, mv, dv)
                            };
                            out.push_str(&jalali_to_words(jy, jm, jd));
                            i = k;
                            continue;
                        }
                    }
                }
            }
            out.push_str(&y);
            continue;
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

/// Convert a Gregorian date `YYYY/MM/DD` (or `YYYY-MM-DD`) to spoken Jalali.
pub fn gregorian_date_to_words(gy: i64, gm: i64, gd: i64) -> String {
    let (jy, jm, jd) = gregorian_to_jalali(gy, gm, gd);
    jalali_to_words(jy, jm, jd)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn gregorian_2026_12_25_is_1405_10_04() {
        // Nowruz 2026 is 2026-03-21 (1405/01/01), so 2026-12-25 = 1405/10/04 (Dey 4, 1405)
        assert_eq!(gregorian_to_jalali(2026, 12, 25), (1405, 10, 4));
    }

    #[test]
    fn gregorian_2014_04_21_is_1393_02_01() {
        assert_eq!(gregorian_to_jalali(2014, 4, 21), (1393, 2, 1));
    }

    #[test]
    fn gregorian_2024_03_20_is_1403_01_01() {
        assert_eq!(gregorian_to_jalali(2024, 3, 20), (1403, 1, 1));
    }

    #[test]
    fn roundtrip_jalali_gregorian() {
        for (jy, jm, jd) in [
            (1403, 1, 1),
            (1404, 10, 4),
            (1393, 2, 1),
            (1400, 12, 29),
            (1399, 6, 31),
        ] {
            let (gy, gm, gd) = jalali_to_gregorian(jy, jm, jd);
            assert_eq!(
                gregorian_to_jalali(gy, gm, gd),
                (jy, jm, jd),
                "roundtrip {jy}/{jm}/{jd}"
            );
        }
    }

    #[test]
    fn jalali_words() {
        assert_eq!(
            jalali_to_words(1404, 10, 4),
            "چهارم دی هزار و چهارصد و چهار"
        );
    }

    #[test]
    fn date_string_recognized() {
        assert_eq!(
            jalali_date_to_words("1404/10/04"),
            "چهارم دی هزار و چهارصد و چهار"
        );
        assert_eq!(
            jalali_date_to_words("1404-10-04"),
            "چهارم دی هزار و چهارصد و چهار"
        );
        // Gregorian year is converted to Jalali
        assert_eq!(
            jalali_date_to_words("2014-04-21"),
            "اول اردیبهشت هزار و سیصد و نود و سه"
        );
    }

    #[test]
    fn date_in_sentence() {
        assert_eq!(
            jalali_date_to_words("این کتاب در 1404/10/04 منتشر شد"),
            "این کتاب در چهارم دی هزار و چهارصد و چهار منتشر شد"
        );
    }

    #[test]
    fn non_date_numbers_untouched() {
        assert_eq!(
            jalali_date_to_words("سال 2014 و 30 زبان"),
            "سال 2014 و 30 زبان"
        );
    }
}
