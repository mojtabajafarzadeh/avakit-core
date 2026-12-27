# 006: هسته OCR بر پایه ریپوی رسمی Bina-0.4-Microscopy-Rust

## وضعیت
پذیرفته‌شده (تصمیم کاربر در تأیید مرحله ۰)

## گزینه‌ها
1. **استفاده از ریپوی رسمی Rust: `https://huggingface.co/Reza2kn/Bina-0.4-Microscopy-Rust` (sha `126d4cc09035b60b204cdb08fa1e68588fa36b8e`)** (انتخاب‌شده).
2. پورت دستی `microscopy.py` (پایتون) به Rust.
3. اجرای پایتون به عنوان sidecar.

## مزایا و معایب
- گزینه ۱: پیاده‌سازی کامل آماده: detection، router، reading order، CTC decoding، RTL text، clean-up. روی `ort = "=2.0.0-rc.15"` و بدون tract. `vocab_bidi.json` دارد. لایسنس CC BY-NC 4.0. عیب: فایل `src/main.rs` یکپارچه است و باید به lib/engine-sdk تبدیل شود.
- گزینه ۲: کاربر گفت «از پایتون پورت نکن».
- گزینه ۳: ناقض معماری Rust host/sidecar و نیازمند Python runtime روی سیستم کاربر.

## تصمیم
گزینه ۱.

فایل‌های مدل و کد از همین ریپو با commit pin: `https://huggingface.co/Reza2kn/Bina-0.4-Microscopy-Rust/resolve/126d4cc09035b60b204cdb08fa1e68588fa36b8e/...`
- `models/reader.onnx` — ۳۲٬۵۹۱٬۴۶۳ بایت — sha256 `59033bc388a3b02387dc23593b62bc8af0eef0e5076d309ae2ffb53381e3a512`
- `models/reader.int8.onnx` — ۸٬۹۱۲٬۷۳۲ بایت — sha256 `6f63a4f371541961c46afe32a7887ff73d173458187eca2971bfd80a06c308e2`
- `models/det_main.onnx` — ۲٬۸۵۰٬۰۰۵ بایت — sha256 `7e7c165543674861b21d38fe69705ad4ca651cdc068cf28ca1fbf8a93cade48b`
- `models/det_print.onnx` — ۲٬۸۴۹٬۹۸۵ بایت — sha256 `1dc6aea3a33db941c0cb991d9820dc81cdbd3e8807aa9ef5a4b9b60d207bd8ff`
- `models/vocab.json` — ۲۰٬۰۰۷ بایت — sha256 `d4330d46b65dca6f328fa6191bf02240c819ad83d9216bd9c78c13de895048dc`
- `models/vocab_bidi.json` — ۳۲٬۸۶۱ بایت — sha256 `a19b9213e7f2831a865182b6c18c9b44522882dc5ad9ba29ba4989c92b6ce8bb`
- `Cargo.toml` — ۹۸۳ بایت (`bina_microscopy` 0.2.0، license `CC-BY-NC-4.0`)
- `src/main.rs` — ۳۰٬۸۲۴ بایت
- `bin/bina-microscopy-linux-x86_64` — ۳۱٬۹۰۸٬۰۱۶ بایت — sha256 `96816a256eb330aa193e57afd8170e53d0b8b027d9cabc313edfe6d9b7c6a222` (باینری آماده لینوکس، مرجع)

API و جزئیات:
- ورودی ONNX:
  - `DetNet`: ورودی `x` با shape `[1,3,h,w]` (نرمال‌شده `/127.5 - 1`)، خروجی `prob` با shape `[1,1,ph,pw]`.
  - `ReaderNet`: ورودی‌های `x` با shape `[n,1,64,p]` و `widths` با shape `[n]` (i64)، خروجی `logprobs` با shape `[n,T,C]`.
- خروجی `Microscopy::run` (JSON):
  `{ "text": "line1\nline2", "lines": [ { "box": [x0,y0,x1,y1], "text": "...", "confidence": 0.93 } ], "detector": "det_main.onnx" }`
- CLI موجود: `bina-microscopy [--models DIR] [--out DIR] [--single] [--reader FILE] IMAGE...`؛ ENV: `BINA_THREADS` (پیش‌فرض 4)، `BINA_SEQUENTIAL=1`، `BINA_TIMING=1`.
- ورودی تصویر: PNG، JPEG، WebP، TIFF با crate `image` 0.25. **PDF رندر نمی‌شود**؛ host پایتون PDF را با `pypdfium2` در ۲۰۰ DPI به تصویر رندر و سپس تصویر صفحه‌ها را به هسته می‌دهد.
- `ort` با featureهای `std`, `download-binaries`, `tls-rustls`, `copy-dylibs`, `api-23`؛ در build لینوکسی `libonnxruntime.a` از `ORT_LIB_PATH` یا آرشیو رسمی ort استاتیک لینک می‌شود (نسخه `=2.0.0-rc.15`، نه نسخه پایدار؛ `rust-version` آن 1.92 است).
- `vocab.json`: دارای فیلد `chars` (آرایه ۱۶۱۷ نماد)؛ `vocab_bidi.json`: map `کاراکتر -> [کلاس ("R"/"L"/"N")، mark: bool]`؛ `Bidi::flip` در `main.rs:361` ترتیب بصری را به منطقی برمی‌گرداند.
- لایسنس: CC BY-NC 4.0. طبق PLAN §2، این هسته در ریپوی جدا (`avakit-engine-bina`) و خارج از installer توزیع می‌شود و در UI هشدار غیرتجاری دارد.
