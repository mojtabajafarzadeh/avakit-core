# 009: پشتیبانی فایل‌های مدل فشرده (.gz) و فقط commit-pinned URLها

## وضعیت
پذیرفته‌شده (تصمیم کاربر در تأیید مرحله ۰)

## گزینه‌ها
1. **ModelManager فایل‌های `.gz` را تشخیص دهد و باز کند (سازگار با VoxaLocal)** (انتخاب‌شده).
2. فایل‌های مدل فقط به صورت باز نشده (`.tzf`, `.onnx`) نگهداری شوند و کاربر خودش باز کند.
3. دانلود از GitHub روی `main` و باز کردن به عنوان پیش‌فرض.

## مزایا و معایب
- گزینه ۱: فایل‌های رسمی `en-fa.tzf.gz` و `silero_vad.onnx.gz` در VoxaLocal به صورت gzip هستند؛ VoxaLocal این کار را در `src-tauri/src/asr/model_manager.rs:108-119` (`decompress_if_gzipped` با `flate2::read::GzDecoder`) و در `import_model_files`/`auto_unpack_bundled_models` انجام می‌دهد؛ حجم دانلود کمتر (~۳۰MB به جای ۳۴٫۶MB برای en-fa). عیب: باید integrity بعد از باز کردن بررسی شود.
- گزینه ۲: تجربه کاربری بد و مغایر با PLAN (مدل‌های همراه installer به صورت `.gz` نام‌گذاری شده‌اند).
- گزینه ۳: URLهای `main` ممکن است تغییر کنند و hash دیگر نخواهند؛ متضاد تصمیم کاربر.

## تصمیم
گزینه ۱:
- تشخیص با magic `[0x1f, 0x8b]`؛ باز کردن در host پایتون با ماژول `gzip`؛ بررسی `sha256` و `size` را manifest برای **فایل دانلودشده** (فشرده) تعریف می‌کند؛ در صورت داشتن `uncompressed_sha256` در manifest بررسی دوم انجام می‌شود (اختیاری، چون PLAN فقط `sha256`/`size` دارد).
- اعتبارسنجی: خواندن ۴ بایت اول برای magic `TZF1..TZF5`؛ اعتبارسنجی کامل مدل (شامل `silero_vad.onnx`) با `load` آزمایشی از هسته Rust انجام می‌شود (host پایتون crate `tinyasr` را فراخوانی نمی‌کند).
- URLها در manifestها به commit pin می‌شوند نه `main` (مثال: `https://raw.githubusercontent.com/amirrezamortazavifard/VoxaLocal/8d642644def2aa88ed47908db3bb71163f25b207/models/en-fa.tzf.gz` و `.../models/silero_vad.onnx.gz`؛ برای Shenava: `https://huggingface.co/Reza2kn/Shenava-Rizeh-v1.6/resolve/ba40e475ebb59484ef5ffbfdd7cb030848525e34/shenava-rizeh-v1.6.tzf`؛ برای pokka: `https://huggingface.co/bgub/pokka/resolve/b446ce463298e0b45565b8885c6ab5d74b5e141e/pokka-mini-q8/...`).
- هیچ دانلودی بدون کلیک کاربر؛ IPv4 در کد hardcode نمی‌شود.
- مدل‌ها داخل git نمی‌روند.
