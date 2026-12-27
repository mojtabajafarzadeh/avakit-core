# 008: decode و تبدیل نرخ نمونه در host پایتون با ffmpeg (جایگزین rubato)

## وضعیت
تصمیم نهایی کاربر (مرحله ۲ از بازبینی معماری): **decode و resample در host پایتون با ffmpeg؛ helper Rust و rubato حذف شد.**

## گزینه‌ها
1. **استفاده از `ffmpeg` در host پایتون برای همه decode و تبدیل‌های نرخ نمونه** (انتخاب‌شده نهایی).
2. crate `rubato` در یک helper Rust جدا (تصمیم قبلی، لغو شد).
3. کپی کردن `AudioResampler` دستی VoxaLocal (تفسیر خطی + فیلتر ۵-tap Hamming هنگام downsampling).
4. واگذاری تبدیل به هر هسته (tinyasr/pokka/dpdfnet خودشان نرخ را تبدیل کنند).

## مزایا و معایب
- گزینه ۱: یک ابزار استاندارد و همه‌کاره (`ffmpeg 6.1.1` در محیط توسعه موجود است) که هم decode (WAV/MP3/OGG/FLAC/M4A) و هم resample با کیفیت بالا و هم تبدیل به PCM f32le را در یک فرآیند انجام می‌دهد؛ host پایتون نیازی به crate Rust ندارد و قانون «host هیچ کتابخانه inference را link نمی‌کند» ساده می‌ماند. عیب: وابستگی به نصب `ffmpeg` روی سیستم کاربر (باید در README و خطای خوانا ذکر شود) و spawn شدن subprocess برای هر فایل (برای فایل‌های کوچک بی‌اهمیت).
- گزینه ۲: کیفیت خوب ولی نیازمند crate Rust جدا، لینک شدن helper و پیچیدگی اضافه در build (و `ort`/tinyasr هم Rust هستند).
- گزینه ۳: کد موجود VoxaLocal ولی ساده و تقریبی (linear interpolation)؛ در VoxaLocal خود rubato تعریف شده ولی جایی استفاده نشده است.
- گزینه ۴: تقسیم مسئولیت‌ها را خراب می‌کند و طبق PLAN host این کار را انجام می‌دهد.

## تصمیم
گزینه ۱:
- لایه `AudioIO` در host پایتون (`python/avakit/infrastructure/audio_io.py`) از `ffmpeg` با این الگو استفاده می‌کند:
  ```
  ffmpeg -hide_banner -loglevel error -i <input> -vn -ac 1 -ar <target_rate> -f f32le pipe:1
  ```
  خروجی PCM f32 LE mono در نرخ هدف است. برای گرفتن اطلاعات فایل (`sample_rate`, duration) از `ffprobe` یا `symphonia`/خود ffmpeg استفاده می‌شود.
- مسیرهای تبدیل:
  - ورودی فایل/میکروفون به نرخ مورد انتظار هسته (برای STT: ۱۶۰۰۰ Hz؛ برای Denoise: `output_rate`/`sample_rate` از مدل ۱۶۰۰۰؛ TTS: ورودی متن، خروجی ۲۴۰۰۰).
  - خروجی TTS (۲۴۰۰۰ Hz) برای ارسال به STT (۱۶۰۰۰ Hz) یا Denoise (۱۶۰۰۰ Hz) در host با ffmpeg تبدیل می‌شود؛ هیچ بخشی به resampler دستی وابسته نیست.
  - voice cloning: ffmpeg خروجی f32 مونو ۲۴۰۰۰ Hz می‌دهد تا هسته pokka آن را به `MimiEncoder::encode` بدهد (حداکثر ۵ ثانیه).
- فرمت‌های ورودی پشتیبانی‌شده: WAV، MP3، OGG/Opus، FLAC، M4A (همه با ffmpeg).
- خطا: اگر `ffmpeg` در PATH نباشد، خطای خوانای `ffmpeg_not_found` با پیام نصب (`sudo apt-get install -y ffmpeg`) برمی‌گردد.
- تست: در `tests/test_infrastructure/test_audio_io.py` برای هر نرخ رایج (8000، 16000، 22050، 24000، 44100، 48000) و هر ۵ فرمت نمونه، خروجی f32 mono با طول مورد انتظار و نرخ درست بررسی می‌شود.
- helper Rust و crate `rubato` در پروژه استفاده نمی‌شوند و از `docs/deps.lock.md` و ساختار پوشه‌ها حذف شدند.
